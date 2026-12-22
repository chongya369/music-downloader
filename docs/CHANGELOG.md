# Deen音乐下载器 更新日志

本文件记录各版本变更内容（最新版本在最前）。

## 0.11.2（2026-12-22）

### 重大变更

- **目录解析统一与回退**：新增 `core/paths.py` 统一解析下载目录；配置目录不存在/非目录时回退默认 `downloads`（不写库、不建配置目录），`GET /api/settings` 暴露 `output_dir_effective` / `output_dir_fallback`
- **Apple 缓存目录固定推导**：`resolve_cache_dir()` 恒等于 `<有效下载目录>/.apple-cache`；`apple_cache_dir` 已废弃（保留键、保存强制置空、启动清空库值、设置页只读说明）
- **AMDL 启动修复**：spawn 前预建缓存/临时目录并注入 `AMDL_DOWNLOAD_DOWNLOADS_DIR` / `AMDL_DOWNLOAD_TEMP_DIR` 环境覆盖（层级高于 amdl.db），旧设备绝对路径不再阻断启动；env 与 PUT 配置同源派生

### 修复

- **迁移设备后 AMDL 启动失败**：amdl.db 残留旧设备目录路径导致启动期 `MkdirAll` 失败进程退出、PUT 纠正永远执行不到的死锁；目录类错误跳过换端口重试，异常附带 amdl 日志尾部
- **回退态历史记录无法删除/重下**：删除安全边界改为生效目录或配置目录任一命中即放行，旧目录文件不存在时仍可继续删库
- **默认目录创建失败静默**：默认下载目录创建失败抛中文错误；只读路径（设置展示/删除边界/`.part` 清理）不产生建目录副作用

### 其他

- 三平台下载、Apple 搬运/GC、删除边界与 `.part` 兜底清理统一走 `core/paths.py`，回退 WARNING 按状态去重
- 新增 `test_paths.py`（8 项）；适配 `test_apple_bridge.py`、`test_apple_routes.py`、`test_path_template.py`
- 版本升至 0.11.2（version.txt / README / 技术文档 / test_app_smoke）

## 0.11.1（2026-12-21）

### 重大变更

- **下载分类路径模板**：新增设置 `path_template`（默认 `{artist}`），支持主歌手/全部歌手/专辑/曲名/年份/平台/音质/歌单 8 个变量与 `/` 多级目录，三平台与 Apple 搬运统一接入
- **模板校验与边界**：保存时拒绝未知变量、绝对路径/盘符/反斜杠/`..`、连续分隔符及超限（最多 6 级、模板 120 字符），非法返回 400 且不落库；渲染后相对路径超 100 字符回退 `{artist}` 并告警
- **渲染与兜底清理**：按段替换后先判空/`.`/`..` 丢弃整段再逐段清洗（不产生「未知」目录）；`.part` 兜底重建接入模板，模板含 `{album}`/`{year}`/`{quality}`/`{playlist}` 等不可重建变量时跳过并告警
- **设置页模板配置**：内置「按歌手 / 歌手-专辑 / 平台-歌手 / 歌手-年份」预设与自定义输入，并展示变量与路径长度说明；仅影响后续新下载，不迁移已有文件
- **失效账号编辑态扫码重登**：网易云/QQ/酷狗编辑弹窗新增与添加弹窗一致的扫码登录区，共用 `QR_UI` 映射的单套轮询逻辑；扫码成功自动回填编辑弹窗 Cookie 输入框，打开/关闭弹窗统一停轮询
- **账号编辑校验与提示统一**：抽取 `_validate_account_cookie` 供添加/编辑共用；`PUT /api/accounts/<id>` 提交非空 Cookie 时先做核心字段校验再刷新账号信息，接口响应新增 `msg`

### 修复

- **编辑账号提交无效 Cookie 无校验**：现与添加账号一致拒绝缺核心字段的 Cookie（网易云 `MUSIC_U` / QQ `uin` 或 `musicid` / 酷狗 `token`），拒绝时其它字段不落库
- **编辑账号刷新失败静默**：提交 Cookie 且刷新字段为空时统一判定失败并在 `msg` 提示「Cookie 已更新，但账号信息刷新失败」；`hint` 非空时以 hint 覆盖文案，失败保留原昵称
- **Apple 搬运接入模板**：`move_to_deen` 新增默认形参 `path_template`/`playlist_name`，`_move_and_finalize` 透传 `task.playlist_name`，`{year}`/`{quality}` 无数据时跳过对应段

### 其他

- 配置项 `path_template` 经 `DEFAULT_SETTINGS` 与 Apple 设置白名单下发；无效模板校验先于任何 `Setting.set`，不产生部分写入
- 新增 `test_path_template.py`（8 组）与 `test_account_update.py`（12 项）；`test_qq_display_name.py` 测试桩补 `abort_check` 形参
- 版本升至 0.11.1（version.txt / README / 技术文档 / test_app_smoke）；同步更新 README、技术文档、教程与常见问题中的当前功能说明

## 0.11.0（2026-12-19）

### 重大变更

- **卡住的任务能立刻让出 worker**：新增「协作式放弃」机制（`core/abortable.py`）——`_safe_get`、三平台 provider `_request`、取流链逐档、元数据重试、封面下载统一改为「可被放弃的等待」（≤0.2s 分段 + `abort_check`）。用户点暂停/删除后 worker 在 1 秒内让出，不再等上游请求自然返回（原最坏数分钟）；被放弃的 daemon 线程拿到响应后自行关闭连接后退出，不写盘、不累积泄漏
- **任务删除语义修正**：删除对「下载中/已暂停/等待中」三态统一生效。消除「暂停全部后立即删除反而继续下载」缺陷（原实现会抹掉尚未被 worker 消费的暂停标记）与 `.part` 孤儿（新增独立清理执行点，不依赖 worker）
- **中止登记升级为携带身份的载荷**：登记载荷含 `reason/song_id/platform/created_at/origin_status/artists/song_name/part_path`，消费时按三分支判定（行不存在=有效 / 身份匹配=有效 / 身份不匹配=作废），防 SQLite 复用 rowid 误伤新任务
- **两类登记物理隔离**：中止登记（`_abort`，供下载循环成员判定）与待清理登记（`_pending_cleanup`，供清理执行点回收 `.part`）拆为两个独立结构，worker 侧 7 处清理点均不触及待清理登记
- **等待中任务插队**：新增持久化两级优先级（`download_tasks.priority`，0=普通/1=优先）。下载队列改为优先级队列（`-priority, 入队序号, pk`），出堆时做惰性失效校验（序号过期即丢弃）。新增 `POST/DELETE /api/tasks/<pk>/prioritize` 与批量 `POST /api/tasks/prioritize`；取消置顶回队尾；重复置顶幂等
- **四平台账号歌单**：`GET /api/accounts/<aid>/playlists` 解除「仅网易云」硬拦截，按平台分发。QQ 新增 `get_user_playlists`（自建 `/user/{uin}/created_songlists` + 收藏 `/user/{euin}/fav/songlists` 合并，缺加密 uin 时仅自建并提示）；酷狗新增 `get_user_playlists`（`/user/playlist` 补入路由白名单）；Apple 新增媒体库系列方法（`/apple-library/*`）与媒体库歌单适配器
- **Apple 媒体库歌单入库**：新增 `playlists.catalog_ref` 列承载 catalog 侧标识（`external_id` 已被 `p.` ID 占用且是「已添加」唯一性判定键，不可复用）；`type` 列复用承载 `playlist_kind`。`favorites` 类（喜爱歌曲）无 catalog 对应物，入库时明确拒绝而非静默入库
- **下载历史页放开在途删除**：判定顺序为「先判本行是否为在途 → 走任务删除语义；本行终态时才查同歌是否另有在途 → 维持阻断」。前端在途行复选框放开、删除文案区分「任务删除」与「记录删除」

### 修复

- **`暂停全部` 后删除任务仍在下载**：`delete_task` 原对 `paused`/`pending` 执行「清除中止登记」，会抹掉 `pause_all` 尚未被 worker 消费的标记，导致下载循环成员判定转 False、传输继续。现改为按 `origin_status` 统一登记，仍在传输时保留 `downloading` 来源并改原因为 `delete`
- **`.part` 孤儿（同进程内暂停→删除）**：worker 在 `DownloadAborted` 的 pause 分支写入精确 `.part` 路径到待清理登记，删除已暂停任务时精确回收。**写入顺序硬约束**：`_consume_abort` 改为先读 `reason` 再分支（原实现先 `pop` 导致 reason 丢失、精确路径无法转存）
- **`iter_content` 静默阻塞 60s**：`idle_timeout` 默认值 60 → 5，无数据静默场景阻塞窗口缩短一个数量级
- **中止登记载荷与字符串比较失效**：载荷改为 dict 后，原 `self._abort.get(pk) == "delete"` 恒为假（删除竞态终检失效）；新增 `_abort_reason()` 统一读取

### 其他

- `models.py` 同步 7 处优先级列 + 5 处 `catalog_ref` 列；**`_migrate_song_ids_to_text` 表重建迁移的 CREATE/INSERT 列清单已同步含 `priority`**（漏改会让存量库升级丢列，阻断级）
- 启动恢复与在途列表排序纳入优先级（`priority DESC + created_at + pk`）；「下载中置顶」语义保持
- 新增测试 `test_abortable.py`（9 项）、`test_user_playlists.py`（14 项）；`test_task_control.py` 新增 T36–T49（14 项）
- 版本升至 0.11.0（version.txt / README / 技术文档 / test_app_smoke / api.py 模块头路由清单）

## 0.10.1（2026-12-17）

### 重大变更

- **Apple「热门歌单」伪榜单**：`/api/discover/playlists?platform=apple` 由「暂不支持」改为可用，用预设关键词（默认「热门歌单」）调 AMDL 目录搜索 `types=playlists` 返回歌单卡片，响应带 `pseudo`/`has_more`/`next_offset`；非官方榜单，顺序为 Apple 相关性
- **Apple 分类词表**：`/api/discover/categories?platform=apple` 静态返回预设关键词表（首项「热门歌单」，无「全部」）；「官方排行榜」仍返回「暂不支持」（AMDL 无 charts 接口）
- **Apple 热门子页 UI**：平台选 Apple Music 时「热门歌单」子标签可见、「官方排行榜」隐藏、排序下拉隐藏；从榜单子页切到 Apple 自动跳「热门歌单」；翻页按 `has_more`/`next_offset`（offset 栈）
- **「已添加」判定键**：`_addedMap` 对 Apple 改用 `playlists.external_id`（`pl.…`），修复发现页卡片与我的歌单判定不一致
- **Apple 下载固定单线程**：AMDL 运行配置固定 `download.max_running_jobs=1` / `download.max_parallel_downloads=1`（默认 3×16）；两键为重启类，`pending_restart` 命中时 `POST /api/v1/system/restart` 原地重启并等待生效；锁定剔除或重启失败写入 `_config_error`（`/api/apple/status` 可见）不阻断启动

### 其他

- Apple 热门歌单每页上限 50（AMDL 搜索上限），三平台仍 1..100；新增 `offset` 查询参数（优先于 `page`），`order` 对 Apple 无语义但仍校验白名单
- 搜索歌单命中不含曲目数与播放量，卡片不展示；封面 `{w}x{h}` 模板替换为 300，未替换成功则置空；词表加载失败/为空时前端兜底为「热门歌单」
- 新增测试 `test_apple_hot.py`；`test_discover_routes` T6 与 `test_apple_routes` AR2 断言按新契约更新；`test_apple_bridge` AB7–AB12 与 `test_apple_client` AC4 覆盖单线程重启链路；版本升至 0.10.1（version.txt / README / 技术文档 / test_app_smoke / api.py 模块头）

## 0.10.0（2026-12-16）

### 重大变更

- **Apple Music 集成（AMDL）**：内置 `api/amdl`（Linux）/`api/amdl.exe`（Windows）子进程桥（`AmdlBridge` + `core/apple/client.py`），设置页新增 Apple 区块与管理员登录代理（含两步验证），状态接口 `GET /api/apple/status`
- **Apple 目录搜索与预览**：搜索支持 Apple Music 平台与歌单类型（按 `has_more`/`next_offset` 翻页，响应带 `url`）；专辑/歌单预览支持 `kind=album|playlist`；列表不显示总数
- **Apple 下载桥**：单曲/专辑/歌单下载经 AMDL 作业，缓存到 `<output_dir>/.apple-cache` 后按 Deen 命名规则搬运（移动）、大小校验、落库歌曲与任务状态，搬运后清理 AMDL 记录
- **Apple 歌单关注与同步**：支持目录歌单链接/`pl.` ID；新增 `playlists.external_id` 与合成 id（`8000000000000` 起）；同步复用既有判定顺序并经 `AppleManager` 入队
- **未知平台严格校验**：8 个发现页端点改为空串回落 netease、非空未知值 400；Apple 在榜单/热门/分类返回「暂不支持」；`test_discover_routes` T6 同步更新
- **Apple 独立失败原因**：新增 13 个 `apple.*` reason_code 与文案（`apple.not_enabled` 随开关移除）；任务以 `platform='apple'`、`account_id=NULL` 复用
- **Apple 账号统一管理**：账号管理页新增「Apple Music」页签与只读卡片，账号落 `accounts` 表（`external_id`/`region`），AMDL 为真相源支持登录/对账/启停/设为默认/测试/登出/删除，写操作仅管理员
- **Apple 服务设置对齐**：设置页删除「启用 Apple Music」开关与登录区块（`apple_enabled`/`apple.not_enabled` 移除），改为 AMDL 服务端口与启停（运行中禁改端口）；状态与账号列表全员只读

### 修复

- **Apple 单曲任务永久卡 `pending`**：AMDL 单曲解析为专辑记录后不再返回 pending 条目，原逻辑按 `q=<song_id>` 查记录恒为空且无超时；现改为 `album_hint` 直读记录、pending 消失后按 5→10→20→30s 退避重提交原 URL 换取权威资源，180s 未收敛则以 `apple.pending_failed` 终态，可重试

### 其他

- 新增 `apple_jobs` 旁表与 `playlists.external_id` 自动补列迁移；不新增 `level_apple`，Apple 音质使用独立设置键
- 新增 8 个 `apple_*` 设置键（启用/自动启动/端口 45604/storefront/无损格式/音质优先级/超时/缓存目录）
- 打包/CI/Dockerfile 纳入 AMDL 二进制与执行位；`DEEN_BUILD_WITHOUT_AMDL=1` 可跳过内置（AGPL-3.0 合规开关）；`api/readme.txt` 补充来源与许可
- 新增测试：`test_apple_client/bridge/mover/manager/playlist/routes/accounts.py`
- 导入/导出账号自动跳过/排除 Apple 行（Apple 账号无 Cookie 可导出）；`accounts` 表新增列由 `init_db` 自动补列迁移，旧库原地可用

## 0.9.1（2026-12-14）

### 重大变更

- **弹窗公告**：登录后弹窗，内容取自 `anncmnt.jyzone.cn/deen-music-dl.md`；服务端启动 20 秒后首抓、之后每 12 小时一次，浏览器不直连源站
- **「不再提示」按公告日期**：记录用户已屏蔽日期（`users.announcement_dismissed_date`），仅当新一期日期更大才再弹；日期由服务端写入，前端不可传参
- **公告按期分节**：文档按 `## YYYY.MM.DD` 分节，只弹最新一期；无可用日期节则整篇不弹并告警
- **弹窗公告交互调整**：去掉「查看全部」与右上角 ×，点遮罩 / 按 ESC 也不再关闭，唯一出口是「知道了」；「不再提示」改为左下角「不再显示此广告」勾选框，勾选只记意图，点「知道了」时才提交（提交失败也关闭并提示）
- **每次登录只弹一次改由服务端 session 控制**：去掉前端 `sessionStorage` 与 800ms 延迟，登录跳转后立刻弹，同一会话内切页/刷新不再弹；总览页「总览」后新增【查看最新公告】，可绕过已读查看最新一期，无公告时提示「暂无最新公告」
- **弹窗公告配置固化**：弹窗公告永久启用、源地址固定为 `https://anncmnt.jyzone.cn/deen-music-dl.md`（开发者写死，不读数据库）；设置页「弹窗公告」卡片（开关、源地址、立即刷新）整卡移除，`/api/settings` 不再下发两项、PUT 两键被忽略
- **弹窗右上角【获取最新公告】**：所有登录用户可点击重新抓取源站并刷新弹窗内容；服务端全局 60 秒节流（重复点击/并发仅一次真实抓取，冷却中返回 429），前端按钮禁用并显示剩余秒数，冷却内点击不发请求
- **二级标题移到正文开头**：公告的 `## 日期` 节标题不再作为日期徽标显示在标题栏（一级标题右侧），改为按源文原样保留为正文开头的二级标题；标题栏仅显示公告标题
- **刷新后默认不勾选**：点击【获取最新公告】且刷新成功、内容有变化时，「不再显示此广告」恢复为未勾选可勾选（覆盖此前已屏蔽导致的已勾选禁用态）

### 修复

- **保存不可写下载目录导致下载失败**：`PUT /api/settings` 在 `output_dir` 被修改时校验新目录可读写（实际建目录并写读探针文件，兼容 Win/Linux 权限差异），不通过则拒绝保存并提示「当前设置下载目录无读写权限，请检查」；默认目录保持不变

### 其他

- 正文用本地 vendor `marked 18.4.1` + `DOMPurify 3.5.1` 渲染（不走 CDN）；链接限 https 且 host 属公告源域名，图片剥离
- 设置项 `announcement_enabled` / `announcement_url` 与设置页「立即刷新」已移除（源地址与启用状态写死）；抓取周期固定 12 小时，不可配置
- 抓取失败保留旧缓存并退避重试（30m→1h→2h→6h）；缓存超 7 天不展示；GB18030 源文档自动解码并告警
- `GET /api/announcement` 支持 `?force=1`（只绕过已读与「本次登录已展示」、不写 session 标记），返回体新增 `dismissed` 字段；前端已读状态全部移除
- `POST /api/announcement/refresh` 改为所有登录用户可用：成功返回最新公告快照并推进 `session["ann_shown_date"]`，失败保留旧缓存且同样占用 60 秒冷却；`GET /api/announcement/status` 仍仅管理员



## 0.9.0（2026-12-12）

### 重大变更

- **下载历史批量操作**：列表新增复选框与全选，可批量删除记录、批量重新下载（保留或删除本地文件二选一）；重下删除该歌 `songs` 行并以新任务替换原记录，成功后计入本月额度。新接口 `POST /api/songs/batch-delete`、`POST /api/songs/redownload`
- **获取收藏歌单**：我的歌单页可按网易云账号拉取全部歌单（自建 + 收藏，100 行/页、私密歌单加标识、勾选批量添加）；新增可空列 `playlists.account_id`，同步时优先使用添加该歌单时所用账号，未绑定或账号已删除则沿用默认账号
- **专辑预览**：专辑搜索结果新增【预览】弹窗，展示专辑曲目与歌手（`GET /api/discover/album-songs`）

### 修复

- **搜索类型重复**：「歌曲名」与「歌手」实际走同一上游搜索接口、结果与渲染完全一致，合并为「歌曲 / 歌手」一项；后端仍接受 `artist` 以兼容旧请求
- **删除文件重下遇到在途任务会丢文件**：`POST /api/songs/redownload` 在 `delete_file=true` 时先删文件后入队，若该歌曲存在未结束任务则入队被跳过，落得「文件已删、记录仍在、无重下任务」。现改为删文件前预检在途任务，命中则不删文件、不入队并单独计数
- **收藏歌单拉取可能死循环**：上游若忽略 `offset` 一直返回同一批，按 id 去重后数量不再增长，原循环永不退出；现增加上游请求次数上限（10 次），超出按截断处理并告警

### 其他

- 升级启动时 `playlists` 表自动补 `account_id` 列，存量歌单为空即沿用默认账号，无需手工迁移；删除账号时绑定该账号的歌单同步回退默认账号
- QQ / 酷狗暂不支持获取收藏歌单，前端点击时直接提示，后端不实现
- 批量删除 / 重新下载接口单次上限 500 条，前端请求超时放宽到 120s（服务端不因前端中止而中断）
- 重新下载同一首歌的多条选中记录时：选中的历史行全部删除、只入队一条任务（此前仅首条被替换，其余残留）；`enqueued` 按歌曲计
- 批量删除「删除记录和文件」的结果文案改按歌曲数口径（该分支按歌曲去重后级联删除）

## 0.8.6（2026-12-08）

### 修复

- **QQ 多版本同名落盘冲突**：解析层取 name 丢掉「(伴奏)/(Live)」等括号后缀，同专辑多版本被写成同一文件且记录均显示成功；改为取完整标题，未知形态回退原名并记警告

### 其他

- **排除关键字对 QQ 生效**：`exclude_keywords`（如 `伴奏`）此前因 QQ 歌名不含版本后缀而不生效，0.8.6 起按完整显示名匹配，历史歌单下次同步会按关键字跳过这些版本
- **存量记录需手工处理**：本次只防止新冲突，已存在的同名共享记录不会自动迁移；删除这类记录时**不要勾选「删除音乐文件」**（该文件被多条记录共享，会一并删掉）

## 0.8.5（2026-12-07）

### 重大变更

- **失败原因分类体系**：按 `schedule`/`fetch`/`meta`/`transfer`/`internal` 分阶段归类共 26 个 `reason_code`；provider 输出结构化 `err_kind`/`err_fatal`，分类不再解析中文 `err`。
- **多档降级诊断**：`get_song_url_with_fallback` 返回 `fallback_trace`（逐档 `level`/`err_kind`/`err_fatal`），主因取首个 fatal，并追加「已降档 A→B」提示。
- **成功态附带提示**：标签未写入时任务仍为 `done`，但任务行显示「音频已落盘，标签未写入（扩展名）」提示（此前用户零感知）。

### 修复

- **失败文案笼统**：原「下载失败（重试耗尽）」「无可用音源」等统一词改为「对象 + 归因 + 建议」三要素，并保留上游码值；`error_code=None` 不再外显为 `None`。
- **Q音 104004/104013 误终止降档**：VKey 获取失败与设备受限改为非终止诊断，继续沿音质链降档；104003 无权限仍立即终止。
- **网易云 -105 需付费被误报无音源**：补映射为「该曲需单独付费购买（上游码 -105）」。
- **本地写入故障反复换号**：`OSError`（路径/权限/磁盘）改为终态，不再切换账号；网络类异常仍换号。
- **Q音付费单曲被误报「需会员权限」**：付费单曲与 VIP 歌同为 104003；对失败曲补查曲目 `pay` 售价，需购买时提示「该曲需单独购买后才能下载（单曲售价 X 元）」且不换号。
- **Q音文案缺上游码**：QQ 取流结果未携带 `result` 码，提示显示「上游码 上游未返回错误码」；现随条目带出，恢复「上游码 104003」。

### 其他

- 新增 `webapp/failure_reasons.py`（分类与文案渲染纯函数）与 `test_failure_reasons.py`（F1-F10）；DB 无迁移。
- 已知限制（本次不修）：QQ `size` 恒为空，传输层无大小校验，试听片段可能被当作完整音源。

## 0.8.4（2026-12-06）

### 修复

- **下载失败提示笼统**：文件传输重试耗尽后一律提示「下载失败（重试耗尽）」，真实原因只在日志；现在大小不足提示「试听片段或音源不完整（常见原因：会员未生效或权益不足）」，其他失败附带末次错误
- **QQ 账号会员状态误判**：绿钻等级过期后仍保留，原按 `identity.level` 判会员，非会员账号显示「绿钻VIP Lv.6」并被当 VIP 账号派单；改为按权益标志位与到期时间判定，取流 104003 等码也透传为「无权限」提示

## 0.8.3（2026-12-06）

### 重大变更

- **下载任务列表分页**：`GET /api/tasks` 默认每页 50 条（上限 200，支持 `page`/`per_page`/`status`），排序改为「下载中置顶」；任务页新增分页控件与每页条数下拉，列表 DOM 从 17×N 收敛到 ≤50 项。
- **轮询改轻量接口**：全站每 2s 拉全量 `/api/tasks` 改为新增的 `GET /api/tasks/status`（响应体 ≤1KB），任务页改为订阅状态事件，仅在计数变化时重拉列表。
- **酷狗 API 服务升级**：内置 `kugou_api_win.exe` / `kugou_api_linux` 更新为 KuGouMusicApi v1.6.3；依赖来源由 Lines98（仓库已不可访问）改为 MakcRe/KuGouMusicApi。

### 修复

- **下载任务页卡顿**：原 0.5s 全量轮询叠加每轮全量 DOM 写入（N=2000 时约 800KB/轮、约 1 万次写入）改为事件驱动 + 按 pk 定点更新进度，单轮最多写 1 项。
- **超大 `page` 参数返回 500**：`/api/tasks`、`/api/songs` 的 `page` 增加上限 100000；此前 offset 超 int64 会让 sqlite3 抛 OverflowError，返回 HTML 错误页而非 JSON。
- **歌单同步误报「网络故障」**：同步接口沿用前端 15s 默认预算，超时中止时服务端仍在后台执行；两个同步入口改为 180s，超时后提示「仍在后台执行，请稍后刷新」。
- **同步逐首 N+1**：200 首由逐首 5~6 次建连 + 逐首提交（纯 DB 约 4.4s）改为一次读连接求 4 个去重集合 + 单事务落库，实测 25ms。
- **上游失败被报成成功**：拉取异常或详情为空时返回 `code 1`「歌单「X」同步失败：无法获取歌单详情」，不再提示「已加入 0 首新歌」。
- **并发重复同步**：按 (平台, 歌单) 加非阻塞互斥；手动同步撞车回「该歌单正在同步中」，定时与「同步全部」跳过忙碌歌单并在结果中列出。
- **酷狗下载报「设备注册失败（响应无 dfid）」**：上游注册接口被拒或返回空数据时全部酷狗任务失败；改为复用上次注册成功的落盘 dfid，报错附上游状态码（与账号会员无关）。
- **搜索/专辑下载误报「请求超时」**：两个入口沿用前端 15s 默认预算，中途中止时服务端仍在逐首入队；改为 180s，超时提示「仍在后台执行」，专辑按钮保持「后台处理中」。

### 其他

- `models.py` 注明 `status IN (...) + ORDER BY created_at` 无法使用 `(status, created_at)` 复合索引，避免日后误加索引。
- 新增 `models.find_success_song_ids_in` / `find_task_song_ids_in`（500/批 IN 查询）；同一歌单重复 `sid` 只落一行；排除关键字配置改为循环外读取。

---

## 0.8.2（2026-12-03）

### 重大变更

- **恢复榜单 / 热门歌单接口**：`/api/discover/toplists`、`/api/discover/playlists`、`/api/discover/categories` 自 0.7.10 下线后恢复（外部调用由 404 恢复 200）；「歌曲搜索」标签内新增「官方排行榜 / 热门歌单」子页，三块子页共用平台下拉。

### 其他

- `/api/toplists` 遗留路由（0.7.9 起前端零调用的死路由）不再恢复，功能由 `/api/discover/toplists` 覆盖。
- 酷狗热门歌单浏览即持久化 specialid→gcid 映射，卡片可直接添加，不再依赖分享链接。

---

## 0.8.1（2026-11-30）

### 修复

- **飞牛/Linux 版启动失败 No module named 'models'**：models.py 用了 f-string 表达式内反斜杠（仅 Python 3.12+），CI 的 python3.11 编译失败被 PyInstaller 静默剔除；已改为复用 _select_list。

### 其他

- **构建防再发**：build.py 打包后回读 PYZ 断言 webapp 顶层模块齐全（缺失即构建失败）；CI Linux/fnOS 构建前增加 compileall 语法闸。
- **订正文档**：删除 build.py 与交付说明中「Linux 上 --paths 失效」的错误根因描述。

---

## 0.8.0-dev（2026-11-30）

### 重大变更

- **数据库层移除 Flask-SQLAlchemy，改为标准库 sqlite3 直连**：业务代码直接执行参数化 SQL，删除 ORM 依赖与 36 处 app_context 包装；表结构与现库逐列一致，旧库原地可用、无需数据迁移。
- **依赖精简**：requirements.txt 删除 Flask-SQLAlchemy；run_web / build 脚本的依赖探测与 PyInstaller hidden imports 同步摘除。

### 修复

- **`GET /api/users` 返回 500**：路由函数 list_users 与 models.list_users 同名导致无限递归（RecursionError）；改为 models.list_users() 调用，用户管理页恢复可用。

### 其他

- **账号信息刷新改返回字段字典**：`_refresh_*_account_info` 原原地改写对象，直连后不会落库；改为返回待更新字段，由调用方 update_account 落库并同步回实例。
- **`download_tasks.updated_at` 全量补齐**：原由 ORM onupdate 代填，直连后所有更新路径（含进度回调、原子认领）显式写入，避免下载历史排序键冻结。
- **写入语义对齐**：songs 成功路径 upsert 省略 downloaded_at/error_msg（防月额度重计）；失败路径保留「已有 success 记录不覆盖」守门。
- **测试与探针适配**：8 个测试套件仅替换数据准备方式、断言语义不变；verify_fix_2026_09_20 与两个汽水探针因依赖已移除/已回档，改为弃用并加退出守卫。

## 0.7.10（2026-11-28）

### 重大变更

- **歌单管理合并为「歌曲搜索」**：取消官方排行榜与热门歌单入口，三平台搜索合并到同一界面用平台下拉框切换；标签页只剩「我的歌单」「歌曲搜索」。
- **下线榜单/热门歌单接口**：/api/discover/toplists、/api/discover/playlists、/api/discover/categories 与遗留 /api/toplists 删除（外部调用 404）；手输榜单 ID 添加与榜单歌单同步不受影响。
- **飞牛卸载可选「保存数据 / 删除数据」**：卸载向导新增数据处理方式（默认保存）；选删除时清除 appcenter/appconf/appdata/apptemp/apphome 下的应用目录含文件夹本身。

### 修复

- **手动密码登录被误标为「飞牛账号免密登录」**：网关模式下模板按部署常量渲染，导致密码会话也被标免密且无「退出登录」；改为按会话认证来源（auth_source）渲染，登出后 30 分钟内不再被自动免密登回。

### 其他

- **网关身份漂移校验**：SSO 会话的飞牛 UID 变化时废弃旧会话并按新身份重建（`FNNAS_SSO_DRIFT=strict` 改为停在登录页），防止未登出直接切飞牛账号时静默继承他人会话。
- **飞牛账号改按 UID 绑定**：新增 users.fnos_uid（唯一）作为免密首选匹配键，用户名改名不再中断 SSO；用户名命中时自动回写 UID，用户管理页支持绑定/解绑与手工填 UID（仅网关模式）。
- **切平台即重搜**：平台/关键词/类型/每页共享一份状态，切平台同步清空旧结果防错平台入队；新增请求序号守卫丢弃过期响应。
- **死代码清理**：三平台榜单/热门歌单/分类方法与发现页卡片样式删除；smoke 新增 S7 校验被删端点与页面结构。
- **卸载删除仅认 purge**：向导值缺失/为空/非法一律按保存处理；路径五重校验（appname、非根、深度、目录名、父目录白名单），应用目录外的下载文件不删。
- **向导缺失即构建失败**：CI 校验 fpk/wizard/uninstall 存在，防止静默打出「无向导＝永远保留数据」的包。

## 0.7.9（2026-11-28）

### 重大变更

- **网关免密登录**：网关模式改用飞牛注入的 X-Trim-* 可信头自动建立会话，修复 App 经 fn connect 打开时登录无反应（WebView 丢弃 iframe 第三方 Cookie，会话无法保持）；网关模式隐藏「退出登录」。
- **管理员可修改用户名**：用户管理页新增「改名」，管理员可改任意用户（含自己）的登录名；会话不中断，但网关模式下用户名是免密登录的匹配键，改名后该账号需手动登录。

### 其他

- TCP 模式（本地 / Windows / Docker）不启用免密逻辑，伪造 X-Trim-* 头无效（测试 G1 锁定）。
- 改名后端校验：去空白后非空、≤50 字符、不含控制字符、全局唯一（前端 maxlength 仅体验层，SQLite 不强制 VARCHAR 长度）。

## 0.7.8（2026-10-15）

### 修复

- **飞牛只读安装目录下旧库搬迁失败导致应用拒绝启动**：rename 失败（源目录只读/跨挂载点 EXDEV）时降级复制模式，目标库仍原子落位、源保留并写 .migrated 标记防陈旧源复活；数据卷不可写等真故障仍拒绝启动。

## 0.7.7（2026-10-13）

### 重大变更

- **文件名默认附加专辑**：新下载命名改为 `歌手 - 歌名 [专辑].ext`，设置 `filename_include_album` 可关闭回退旧命名；存量文件不迁移，已入库记录的文件路径不受影响。
- **存量默认口令 admin 强制改密**：升级前从未改密的 admin，登录时若口令仍为 admin123 会补置首登强制改密；普通用户不检测。

### 修复

- **同名不同版本歌曲下载假成功**：QQ 音源 size 恒空致同名文件直接跳过且按成功记录，Live 版实际未落盘；专辑参与命名后各版本独立落盘，另增 `overwrite_existing` 开关（默认关闭）可强制同名重下。
- **旧库搬迁失败静默换新库**：搬迁遇占用/权限错误时旧版静默用空库启动并触发强制改密假象；现回滚已搬文件并拒绝启动，空库建 admin 时输出「数据落点漂移」WARNING 供诊断。

### 其他

- 改密成功即清除该用户登录失败计数，避免既有锁定误伤新密码登录；强制改密页新增数据目录漂移自救提示（发现数据丢失先恢复旧数据目录再改密）。

## 0.7.6（2026-10-02）

### 修复

- **SVIP 会员显示为黑胶VIP**：新版 SVIP 账号 account.vipType 恒返 11（上游老编码已弃用）；现经 /vip/info 的 redplus 包判定，账号刷新后正确显示 SVIP。

## 0.7.5（2026-09-30）

### 重大变更

- **酷狗歌单分享链接直加**：App 分享短链/网页版歌单链接/纯数字 specialid 均可直接添加，不再要求「先浏览热门歌单」；gcid 经 PC 页面兜底换算并持久缓存，添加与每日同步共用。

## 0.7.4（2026-09-28）

### 修复

- **专辑榜单添加失败误导排查 Cookie**：QQ「畅销实体专辑排行榜」等专辑/非歌曲类榜单本无歌曲列表，添加失败却提示「请检查 ID 或 Cookie」；现发现页置灰标为「非歌曲榜」，手输 ID 时明确提示「无歌曲列表，无法添加」。

## 0.7.3（2026-09-27）

### 修复

- **飞牛应用启动失败**：API 桥接改为 Web 服务就绪后后台异步拉起，网关 socket 不再被 API 探活阻塞（0.7.1/0.7.2 最坏阻塞 6×60s 撞上飞牛 60s 启动窗口）；API 未就绪期间首个业务请求自动等待/拉起，行为不变。

## 0.7.2（2026-09-27）

### 重大变更

- **外部审计 34 项修复**：会话密钥持久化、首登强制改密（默认账号与密码不变）、登录跳转站内校验、设置页管理员校验、并发入队去重、进程派生竞态、桥接端口重试等，逐条见《修复方案-外部审计34项-最终版-2026-09-27.md》。
- **行为变更**：默认账号 admin123 首次登录会强制修改密码后才可使用；打包脚本清理旧产物改为白名单保护，不再整目录删除（downloads / 日志 / 数据库 / secret_key 保留）。

### 修复

- **安全类**：SECRET_KEY 每次重启随机导致登录态全失效、登录后跳转可构造为外站（含反斜杠 / 控制字符变体）、非管理员可保存设置与清空元数据、下载大小校验缺上限——均已修。
- **稳定性类**：并发触发同首歌重复入队、全部账号月额度满时任务永久空转等待、酷狗歌单分页条数不符 / 无 mixsongid 崩溃、QQ 歌单 id 非数字 500——均已修。

### 其他

- fnOS 启动脚本空变量早退、超时强杀、健康检查与日志超限截断；酷狗音质降级改为客户端逐档尝试；README 新增额度统计口径说明。

## 0.7.1（2026-09-27）

### 修复

- **歌词开关失灵**：「嵌入歌词」与「写入元数据」此前被同一个开关门控，只勾前者时歌词写不进文件；现二者独立生效、互不越界（关闭「写入元数据」不再覆盖标题/封面等已有标签）。
- **歌词被抹**：关闭「嵌入歌词」后重写标签，会把已嵌入的歌词整段清掉；现按开关处理，关闭即不触碰歌词。
- **格式间不一致**：MP3 与 FLAC / OGG 的歌词落盘语义不一致；现三者对齐（逐条见《修复方案-歌词落盘双缺陷-2026-09-26.md》《修复方案-元数据开关未生效-2026-09-27.md》）。

### 其他

- **fnOS 安装包内 API 二进制补执行位**：fpk 组装时为三个 Linux API 二进制显式 `chmod +x`（Windows 提交丢失执行位），不再依赖安装目录属主碰巧可写时的运行时兜底。
- 新增 `test_lyric_write.py`（10 项），锁死歌词落盘语义与两个开关的独立性，防回归。

## 0.7.0（2026-09-20）

### 重大变更

- **音质档位扩展**：网易云新增 5 档、QQ 新增 2 档（仅 `jymaster` 进统一降级链，其余档不进链、无权益时直接失败）。
- **`.ogg` 元数据完整写入**：新增 `write_ogg_tags`，字段集与 FLAC 对齐（含封面，按 Vorbis Comment 写 `METADATA_BLOCK_PICTURE`）。
- **下载任务控制**：单任务「暂停 / 继续 / 删除」+ 全局「暂停全部 / 继续全部」，新增 `paused` 状态与断点续传。

### 修复

- **歌单同步因上游 null 字段整体崩溃**（原返回 500）：解析层逐字段归一 + 逐条容错，无 `id` 占位曲目在去重前拦下。
- **空值引发的故障**：失败写入 `None` 卡死任务、标签写不进去、若干接口 500、同步失败返回 HTML 报错页 —— 均改为入口归一 + 明确错误响应。
- **任务状态与并发**：暂停被失败标记覆盖、删除与入库竞态产生幽灵记录 / 孤儿文件、删除限额等待中的任务白占 worker —— 均已修。
- **代码审查 28 项**：类型与空值契约、参数与白名单校验、并发与资源（`preexec_fn` / Session 复用与泄漏）、不中断不失控（无限翻页 / 瞬时断连误换号 / 自动同步静默中断）四类，逐条见《修复方案-2026-09-20》。

### 其他

- **行为变更**：曲名 / 歌单名为空不再兜底「未知歌曲」，改为记明确失败（恢复需手动重试；添加歌单空名直接拒绝）。
- `Downloader.download()` 返回值改为 `DownloadOutcome(path, produced)`。
- 新增任务控制接口与启动恢复；设置页值域扩展至 10 档；README / 技术文档已同步；新增 `test_quality_ext.py`（32 项）。

## 0.6.3（2026-09-17）

### 修复

- **特定歌曲下载永久卡「下载中」**：下载 CDN 直链时 `requests` 的 `timeout` 只覆盖 TCP 连接与读取、**不覆盖 DNS 域名解析**——特定歌曲的 CDN 域名一旦解析挂起（DNS 故障 / 污染 / 代理异常），请求会无限阻塞，任务一直「下载中」且串行队列被无限期占用（表现为某几首歌卡住、进度不动、多次运行反复出现）。改为请求阶段放入守护线程并限制等待 `timeout+10s`（覆盖 DNS 挂起，超时即放弃本次尝试），流式阶段追加双重兜底（60s 无数据 / 单首总时长超 15 分钟立即中断），超时后按原机制重试 3 次，仍失败则标记失败可手动重试，正常歌曲下载不受影响
- **飞牛/NAS 以非 root 用户启动即崩溃**：`@appcenter` 安装目录文件属主为 root，非 root 运行进程每次启动对 `ncm-api`/`qqmusic-api`/`kugou-api` 二进制强制 `chmod 0o755` 必抛 `PermissionError: Operation not permitted` 直接退出。改为兜底式权限处理：chmod 失败先忽略（执行位由打包/安装时以 root 设置），改用 `os.access(X_OK)` 校验，文件已可执行即正常启动；仅当「改不了权限且确实不可执行」才报错并提示手动 `chmod +x`
- **fnOS 日志只显示警告/报错、INFO 不可见且 webapp.log 缺失**：日志初始化在部分 import 之后执行且 `basicConfig` 非强制，root logger 一旦被抢先配置 INFO 即失效；frozen 打包时日志目录按 exe 所在目录（安装目录，只读）计算，`logs/webapp.log` 建不出来只能降级仅控制台。日志初始化移至模块最前并加 `force=True` 强制 INFO 生效，控制台流兜底 `sys.stdout or sys.stderr`；fnOS（注入 `APP_DATA_DIR`）下日志改落可写数据卷 `data/logs/webapp.log`，本地与普通打包仍落 `_ROOT/logs` 行为不变
- **API 二进制无法执行时拖垮整个 Web 服务**：`Popen` 在 exec 被系统拒绝（无执行权限 / 架构不匹配 / 缺 glibc 加载器 / Windows WinError 193 等）时抛 `OSError`，而 `main()` 与 Web 启停接口均只捕获 `RuntimeError`，异常逃逸导致整个服务启动失败。三个 bridge 的 `start()` 统一把 `OSError` 转为带原因的 `RuntimeError`，API 启动失败仅记警告日志，Web 服务正常启动，可在设置页查看状态并手动重试

### 其他

- **运行时日志落盘**：webapp 日志由仅控制台输出改为控制台 + `logs/webapp.log`（UTF-8），取流失败、下载超时/重试的具体原因（DNS 挂起 / 连接超时 / 空闲超时）均可事后查档定位；日志目录不可写时自动降级为仅控制台，不影响启动

## 0.6.2（2026-09-14）

### 修复

- **SQLite 并发读写锁冲突**：下载工作线程写进度与前端轮询并发时，读语句偶发 `database is locked`（默认 rollback journal 模式下写事务 commit 独占库文件）；连接级启用 WAL（读写并发，读不再被写锁阻塞）+ `busy_timeout=30000`（锁冲突等待 30s 而非立即报错）
- **QQ 专辑搜索曲目数恢复**：新服务端搜索响应无曲目数字段（切换前旧服务端 song_count 已随切换消失，此前恒显示 0），改为按专辑并发探测 `/album/{mid}/songs?num=1` 的 total_num 补齐（8 并发，失败降级显示 "—" 不阻断搜索）
- **QQ 专辑歌曲列表分页聚合**：单页 200 上限改为循环翻页取全量，超长合辑不再截断；分页中途失败 fail-loud 返回空列表，防静默下载半张专辑

## 0.6.1（2026-09-13）

### 修复

- **网易云扫码 Cookie 规范化**：内置 ncm-api 服务端按 `;\s+` 正则解析请求 Cookie 头，无空格分隔时整串会被当成单个 cookie，MUSIC_U 丢失导致登录态降级为匿名；`set_cookie` 与扫码 Cookie 提取统一规范化为 `k=v; k=v`（分号+空格）格式
- **网易云扫码假成功拦截**：803 授权成功后再调 `/login/status` 校验登录态，MUSIC_U 未生效时不再静默当成成功，改为提示重新扫码
- **二维码防缓存**：key/create/check 链路统一携带 timestamp 参数（create 补充 platform=web），避免 CDN/代理缓存导致二维码或登录态检查复用旧响应
- **扫码过期提示保持可见**：二维码过期时仅停止轮询、保留面板，过期提示不再被隐藏（此前隐藏面板会让校验结果写到不可见元素上）
- **网易云账号信息刷新修正**：`profile` 为空即匿名态（`/user/account` 未登录也返回 code=200），不再覆盖账号原有昵称/会员信息，改为返回「Cookie 未生效，请重新扫码获取」；昵称权威字段改取 `profile.nickname`（`account.userName` 为登录名非昵称）；会员类型沿用 `account.vipType`（经典 0/11/12 语义，与展示映射一致；`profile.vipType`、`/vip/info` 的 vipCode 均非展示编码，弃用）
- **QQ 专辑搜索高亮标记移除**：专辑搜索接口加 `highlight=false`，关闭关键词 `<em>` 高亮（歌手/专辑名携带 `<em>` 导致前端展示异常）

## 0.6.0（2026-09-13）

### 重大变更

- **QQ 音乐 API 服务端切换（FastAPI 版）**：内置 qqmusic-api 二进制更换为 FastAPI/uvicorn 架构，`client.py` 核心重写——响应解析 `{code,msg,data}`、标准 Cookie 传凭证（uin/qqmusic_key 自动映射 musicid/musickey）、取下载链接两步化（`get_song_urls` + CDN dispatch 拼接）、音质改整型枚举（hires 13 / lossless 12 / flac 7，降级 128 保留）、歌曲详情 50 首一批、榜单与歌单详情客户端按 100/页分页聚合；`bridge.py` 配套修复环境变量名（`QQMUSIC_SERVER_HOST/PORT`）与就绪探测（`/` 根端点校验）
- **三平台扫码登录全对齐**：新增 QQ/微信扫码（双按钮）与网易云扫码登录，三平台共用前端状态机与酷狗语义 status（0=过期 1=等待 2=已扫 3=拒绝 4=成功）；扫码落库 Cookie 与手工录入格式一致，添加账号校验零改动；分类歌单降级：新服务端无等价接口，热门歌单改走官方推荐歌单单页、分类固定「全部」

### 功能

- **QQ 账号页昵称 + 会员到期时间显示**：homepage 接口取昵称（失败不清空存量）；`userinfo.expire` 缺失时从 `identity.*_end` 解析（兼容带时间与纯日期两种格式，主会员档位优先）
- **微信登录 Cookie 兼容**：musicid 补 wxuin 兜底（修复微信扫码账号 422），wx 系字段别名映射供 W_X_ 凭证续期；账号 Cookie 强校验兼容 musicid
- **QQ 歌词可用**：新服务端提供 `/song/{mid}/lyric`（原服务端恒空）
- **下载元数据增强**：MP3 双 USLT 帧（原文/翻译歌词）、TRCK/TPOS/TPE2 帧、年份帧 TYER→TDRC（ID3v2.4）；FLAC 加 tracknumber/discnumber/albumartist/translation；网易云经 `/album` 补全音轨/碟号/专辑歌手（按专辑缓存），QQ/酷狗 meta 同步补全；详情/歌词空结果 1s 重试 1 次

### 修复

- 错误语义：401/422 确定性错误不重试，429 保留重试；账号页昵称仅非空时覆盖，防误清空
- **fpk 部署 QQ 扫码「API 进程异常退出」**：qqmusic-api 启动即在 cwd 下写 `web/data/` 运行时文件，fpk 安装目录只读导致进程秒退；运行时 cwd 改为数据目录 `qqmusic/` 子目录（尽力复制 config.toml 保留限流配置；源码/普通打包行为不变），秒退报错附带 exit code 与日志路径
- **网易云扫码恒「等待扫码」**：轮询请求加 `noCookie=true` + `timestamp` 防缓存参数；上游原始状态码落日志（INFO/未知码 WARNING 含响应体）便于定位；ncm-api 匿名令牌目录改为应用数据目录下持久 `tmp/`（fpk 系统临时目录可能被清理或首启刷新失败致令牌为空，导致 check 恒 801）

### 构建与打包

- `api/config.toml` 新增本机限流豁免（新服务端默认 60 次/分/IP，批量下载会触发 429）；`build.py` 打包复制 config.toml；`api/readme.txt`、`docs/技术文档.md` 同步更新
- 三平台 API 子进程 stdout/stderr 落日志文件（`APP_DATA_DIR/logs/`，目录不可写自动回退关闭日志），进程秒退的真实原因不再被吞掉

## 0.5.1（2026-09-10）

### 功能

- **歌单下载上限由 1000 首放宽到 9999 首**：添加歌单弹窗、我的歌单每行数量输入、设置页默认下载数量及后端校验（`POST/PUT /api/playlists`、`default_playlist_limit` 取值范围）全链路同步放宽
- **网易云大歌单分页拉取**：歌单曲目超过 1000 首时经 `/playlist/track/all` 接口分页补齐（每页 500 首，取满 limit 或取完即止）；分页接口失败自动回退 `/playlist/detail` 的前 1000 首
- 酷狗歌单曲目分页页数上限按 limit 动态计算（原先写死最多 10 页 = 500 首，QQ 本身无此限制）

### 界面

- 歌单页切回「我的歌单」标签时自动重新拉取列表：发现页 / 弹窗新添加的歌单立即可见，无需刷新整页
- **下载任务进度 0.5 秒刷新**：任务列表轮询间隔 2s → 0.5s，并改为增量更新 DOM（复用已有节点，仅更新进度条 / 状态徽章 / 错误信息），消除高频刷新下的闪烁卡顿；后端进度写库粒度同步收紧为进度变化 ≥1% 或每 0.5s 一次

## 0.5.0（2026-09-10）

### 重大变更

- **飞牛 fnOS 统一网关适配**：新增 `FNNAS_GATEWAY_SOCKET` / `FNNAS_GATEWAY_PREFIX` 环境变量驱动的 Unix Socket 监听模式；`PrefixMiddleware` WSGI 中间件剥离网关前缀并写入 SCRIPT_NAME，路由 / url_for / 静态资源自动携带前缀；非网关模式保持原 TCP 行为不变（本地 / Windows / Docker 不受影响）
- **应用标识与产物统一改名 `deen-music-downloader`**：PyInstaller 产物 exe 与 `dist/` 目录、fnos 应用标识（manifest appname、ui/config 键名）、Unix Socket 与统一网关前缀（`/app/deen-music-downloader`）整体更名；zip 内可执行文件为 `deen-music-downloader(.exe)`，fpk 内为 `server/deen-music-downloader`
- **fnos/ fpk 打包源入库**：manifest、`cmd/` 全套 9 个生命周期脚本（`main` 为主脚本：注入网关 Socket / 前缀 / 数据目录三个环境变量，PID 与日志管理，启动等待 socket 就绪最长 60s；其余 8 个为 fnpack 1.2.3 强制要求的 no-op 脚本）、config、桌面图标；fnpack 打包工具二进制随仓库内置（官方 1.2.3，避免外部下载源失效）
- **CI 新增 build-fnos 产物**：GitHub Actions 新增 `build-fnos` job（Debian 12 容器构建 Linux 二进制 → fnpack 打包 `.fpk`），随 Windows / Linux zip 一并产出
- **README 精简重写**：面向用户的安装 / 快速上手 / 配置 / FAQ 文档；技术栈、目录结构、核心机制、数据模型、API 概览等开发细节移入 `docs/技术文档.md`

### 功能

- 网关模式首启：默认下载目录自动固定到数据卷绝对路径，用户手动改过的路径不受影响
- Session cookie 隔离：专属名 `md_session` + 前缀路径绑定，与同域其他 fnOS 应用互不冲突

### 修复

- 前端统一网关前缀适配：`api()` 请求、401 跳转、账号导出均拼接 `APP_BASE` 前缀；模板链接统一改用 `url_for`（网关模式下不再脱前缀 404）

### 构建与发布

- **CI 产物名带版本号**：`deen-music-downloader-v<版本>-win-x64.zip` / `-linux-x64.zip` / `-v<版本>.fpk`
- manifest 版本号以 version.txt 为唯一来源：CI 组装 fpk 时 sed 覆盖，仓库内 manifest 不再手动同步
- **fpk 上传 Release 改为 fail-loud**：`gh release upload` + find 定位；softprops 的 files glob 失配只打 warning，曾导致 .fpk 在 Release 中静默缺失
- fnos 图标资源整理（ICON.PNG / ICON_256.PNG / app/ui/images）

### 文档

- 新增《初次使用教程》（docs/初次使用教程.md，含界面截图）
- README / 技术文档一致性修正：fnOS 网关前缀更名同步、音质配置默认值与 `DEFAULT_SETTINGS` 字面值对齐（默认空串，回退旧全局 `level`，其缺省 exhigh）

## 0.4.2（2026-09-07）

### 功能

- **API 服务默认随程序自启**：网易云 / QQ 音乐 / 酷狗三个 API 服务的 `auto_start` 默认值由 `false` 改为 `true`，新装环境下启动程序即自动拉起；已保存过设置的存量库不受影响，可在设置页手动开启
- **历史页失败记录批量清除**：失败重试栏新增「清除失败记录」按钮，配套 `DELETE /api/songs/failed` 接口一次性清理 download_tasks + songs 两表的全部失败记录（失败记录无本地文件、无下载中竞态），清除后歌曲可重新下载
- **失败重试栏常驻提示**：只要存在失败记录即显示重试栏（原先仅"失败"筛选下可见），任意筛选视图均可一键重试或清除
- **分页省略号**：历史页码过多时中间页码收起为省略号（首页 … 当前页 ±2 … 末页），不再平铺全部页码

### 界面

- 设置页「下载设置」布局调整：下载目录独占整行，三平台音质下拉并排同一行

### 文档

- README：三个 API 服务 `auto_start` 默认值说明同步更新

## 0.4.1（2026-09-07）

### 重大变更

- **音质按平台独立配置**：设置页「音质等级」由单一全局 `level` 拆分为三平台独立下拉（`level_netease` / `level_qq` / `level_kugou`），并新增「目标音质不可用时自动降档」开关（`enable_quality_fallback`）；未单独设置时自动回退旧全局 `level` 兼容迁移，保存旧值不会被静默覆盖
- **音质自动降档链**：`MusicProvider` 新增 `get_song_url_with_fallback` / `quality_chain`，目标档取不到流时沿音质链逐档向低档回退（standard ← exhigh ← lossless ← hires），实际生效档位回填到下载记录 `quality` 字段；QQ 档位经 `quality_key` 去重（hires/lossless 同为 flac、exhigh/higher 同为 320）避免重复请求，酷狗禁用外层降级（client 内部已有完整降级链）
- **取流失败诊断透传**：网易云 get_song_urls 接口整体失败不再吞成空列表，返回带 `err` 诊断的占位结构；`_transform` 透传 `code`/`err`/`level` 等字段，失败原因分类更精确（取流失败[err] / 无音源(-110) / 试听片段 / 无可用音源）；-110 无音源直接终态不再换号空转

### 功能

- 历史页删除弹窗：成功记录删除时二选一「仅删除记录」/「删除记录和文件」；失败/跳过记录直接确认删除
- `DELETE /api/songs/<pk>` 支持 `?delete_file=1`：先删除本地文件再级联删除该歌曲（song_id+platform）所有歌单关联记录；仅删记录时若歌曲无其他 done 任务引用则一并清理 songs 表，重新下载不再被"已下载"去重拦截
- 删除文件安全校验：只允许删除下载目录内的文件（`_delete_song_file`），路径越界拒绝删除；歌曲正在下载中（pending/downloading）时阻断删除防竞态（仅删记录/删文件两种模式均阻断）；文件删除失败整体中断、数据库不动

### 修复

- 网易云接口级失败（如登录态失效）不再被误报为"无版权或需VIP"，避免换号空转与误判
- **酷狗降级音质档回填错误**：登录态高音质失败、v5/v6 降级 128 兜底成功时，下载记录音质仍误按原目标档回填（请求无损实际落 128k 却记 "lossless"）；改为跟踪实际生效档，且目标档 hash 缺失时直接回落 128 档请求
- **网易云试听片段禁止下载**：`freeTrialInfo` 命中时试听 URL 视同取流失败——接力模式自动换更高权益账号；降档链遇试听自动跳档继续向低档找完整音源（fee=8 低音质免费歌可拿到完整 128k）；全档试听则标记失败"试听片段（会员未生效或权益不足）"，不再把 30 秒片段当完整歌曲静默下载成功
- 旧全局 `level=higher`（192k，新 UI 已不支持）迁移：设置页读取时归一到 exhigh，select 不再显示空白
- 历史页删除：仅删记录模式同样阻断"该歌曲下载中"的记录（原先仅删文件模式阻断），防与下载 worker 竞态导致状态更新落空

### 文档

- README：配置表拆分为三平台音质项 + 降档开关；`/api/songs/<pk>` 删除接口补充 `delete_file` 参数说明

## 0.4.0（2026-09-05）

### 重大变更

- **酷狗音乐平台完整接入**：新增 `core/providers/kugou/`（`KuGouProvider` + client + bridge + 链接解析），注册到 `registry.py`；内置 kugou-api 二进制进程管理（默认端口 45603），Web「设置」页可配置端口、一键启停、`auto_start` 与自定义 API URL
- **酷狗扫码登录**：账号页「添加账号」弹窗新增扫码登录（生成二维码 → 酷狗 APP 扫码 → 轮询状态自动填入 `token=xxx;userid=xxx` Cookie），配套 `/api/kugou/qr/create`、`/api/kugou/qr/check` 接口
- **酷狗账号全链路支持**：Cookie 核心字段强校验（须含 `token`）、添加后自动刷新账号信息（昵称/VIP）、登录测试附带下载能力实测、`vip_text_for` 归一为「VIP会员/非会员」
- **下载链路适配**：歌名权威化（详情接口纯歌名覆盖歌单合并串「歌手 - 歌名」）；主歌手按 `/`、`、` 分隔符统一拆分；酷狗取流失败追加底层诊断（v5 status / v6 _errno）到失败原因
- **静态资源缓存控制**：模板新增 `static_v()`（mtime 缓存戳 URL）并覆盖全部页面，HTML 响应加 `Cache-Control: no-cache`，解决改 JS 后浏览器缓存不失效问题

### 功能

- 网易云 / QQ 音乐 / 酷狗音乐三平台账号管理、调度与下载
- 酷狗匿名音质封顶 128kbps，登录态走 v5 取流接口返回真实高音质（320/FLAC/Hi-Res），高音质失败自动降级 128 重试
- 酷狗歌手拆分兼容「、」分隔符（酷狗搜索链路返回格式）
- **数据库位置可配置**：启动参数 `--data-dir <目录>` 或环境变量 `APP_DATA_DIR` 指定数据目录，数据库固定为 `<目录>/downloads.db`（目录不存在自动创建，两者同设时参数优先）；未指定时行为不变（打包后 exe 同目录 / 开发态项目根）
- **旧库自动迁移**：数据目录被指定且程序目录存在旧 `downloads.db` 时，首次启动自动搬迁（含 SQLite `-journal/-wal/-shm` 附属文件）；目标位置已有数据库时不覆盖；启动日志输出实际数据库路径
- `reset_password.py` 支持同样的 `--data-dir` / `APP_DATA_DIR` 位置规则
- **飞牛 fnOS fpk 适配**：打包工程 `cmd/main` 以 `--data-dir "$TRIM_PKGVAR"` 启动，数据库按官方规范落在 appdata（var）目录而非 appcenter 程序目录，覆盖升级后旧库自动迁入

### 已知限制

- 酷狗音乐 API `/user/detail` 未返回到期时间字段（vip_expire_ts 恒 0），账号页显示「酷狗未提供」
- 酷狗翻译歌词（tlyric）接口固定为空，仅返回纯歌词 lrc
- 酷狗 `/search?type=song` 已失效，搜索单曲走专辑中转 + 歌手中转

### 构建与运行脚本

- **API 二进制随仓库内置**：三平台预编译二进制（网易云 / QQ 音乐 / 酷狗音乐）从"不随源码分发"改为入库跟踪（.gitignore 放行 `api/*.exe`），源码 clone 即可运行，无需手动准备
- `build.py`：`post_pack` 自动将源码 `api/` 中当前平台的三个二进制复制进产物 `dist/music_downloader/api/`，缺失时生成占位提示文件（不中断打包）
- `build.py` / `run_web.bat`：API 二进制清单扩展为三平台（网易云 + QQ + 酷狗）
- `run_web.bat`：依赖安装先走官方 PyPI，失败自动回退清华镜像；启动前逐项检查三个平台二进制
- `api/readme.txt`：更新为入库说明（内置版本来源 + 升级覆盖方式），并新增酷狗音乐（KuGouMusicApi）二进制说明
- `.gitignore`：新增 `kugou_api_*`、`api/.kugou_gcid_cache.json`

### 修复

- `build_win.bat`：Python 版本解析改为单行 `for /f` + 标记跳转，规避多行 `if ( )` 块解析 bug

### 文档

- README 更新为三平台说明（账号/歌单/配置项/API 概览/FAQ/打包说明）
- README 新增「数据库位置」章节（`--data-dir` / `APP_DATA_DIR` / 旧库自动迁移 / fpk 部署说明）

## 0.3.1（2026-08-29）

缺陷修复版本：修复 22 项已知问题（含 2 项 P0 级构建崩溃 / 下载风暴隐患），无新功能。老库首次启动会自动执行数据库迁移，建议升级前备份 `downloads.db`。

### 修复

**P0（构建与下载链路致命问题）**

- **接力模式无限递归**：多账号接力下载失败后切换账号无终止条件，坏 Cookie 账号会引发请求风暴；现在同一首歌按「已尝试账号集合」各尝试一次后即失败，失败原因标注「已尝试 N 个账号」
- **失败歌每轮同步重复入队**：`failed` 状态歌曲在每日定时同步时反复重新入队，并与接力切换叠加成风暴；现在同一歌单内曾失败的歌曲自动同步不再重试（日志输出「曾失败跳过 N 首」）

**数据一致性与迁移**

- **songs 表复合主键（含迁移）**：主键由单列 `id` 改为 `(id, platform)`，网易云数字 ID 与 QQ songmid 撞号时不再互相覆盖；启动时自动执行幂等的表重建迁移（单事务失败整体回滚，二次启动自动跳过）
- **重试丢失 VIP 标记**：重试失败歌曲时新建任务未携带原 `fee`，VIP 歌会被分给非 VIP 账号；现在删除旧记录前显式读取并透传
- **失败记录覆盖成功记录**：同首歌已有成功记录时，其他任务失败不再覆盖 songs 表的成功记录
- **重复 skipped 记录**：同一歌单重复同步会产生重复的「已下载」行；查重带上 platform 并去掉 status 限定，并为 `download_tasks` 新增 `(platform, song_id)` 与 `(status)` 两条查询索引
- **搜索结果「已下载」标记对网易云恒失效**：已下载 ID 集合存为 str 而比较用原始值（int），徽章与按钮禁用从未生效；统一 str 化比较（QQ 平台原本正常）
- **QQ 榜单空歌误判**：榜单详情改为仅按歌曲列表判空，有榜单元数据但无歌曲时不再被当作有效数据
- **QQ 音质降级扩展名**：匿名降级 128k 时按实际降级集合将扩展名修正为 mp3，不再依赖 URL 后缀猜测
- **账号导入脏值**：导入 / 添加 / 编辑账号的 `quota_limit`、`vip_type`、`sort_order` 统一经 `_safe_int` 收敛，非数字字符串不再落库导致账号选择中断

**设置与输入防御**

- **保存设置端口校验误伤**：不带端口字段的裸 API 部分更新不再被「API服务运行中」误拦；JSON 数组 / 字符串体返回 400 而非 500，并为全部 13 处 JSON 请求体统一添加类型防御
- **数值设置无校验**：`max_retries`、`sync_jitter` 等六项数值设置保存时非法值回退默认、越界钳制上下限并在保存结果中提示；读取点（小时限额 / 同步抖动 / 重试次数）坏值自动回退默认，不再抛异常

**界面**

- 小时限额暂停无提示：全部账号达每小时上限时，任务卡显示「所有账号小时限额已满，等待恢复后自动继续」，恢复后自动继续并清除提示（等待改为轮询，恢复即提前结束）
- 修正运行 / 构建脚本的过时路径提示（`source/api` → `api`），Linux 构建完成提示补充 QQ API 二进制放置说明

### 安全

- 账号 Cookie 导出（含全部明文 Cookie）改为**仅管理员**可用，普通用户不显示导出按钮且账号页其余功能不受影响；其余账号操作维持登录即可（单人工具定位）
- 登录接口限速：同一 用户名+IP 连续失败 5 次锁定 10 分钟
- 修复登录 `next` 参数开放重定向（拦截 `//host` 与 `/\host` 协议相对变体）
- 酷狗音乐定位为预留平台：添加弹窗禁选、页签标注「预留」、后端显式拒绝 `platform=kugou` 的添加请求
- XSS 加固：转义歌单名 / 分类名 / 封面 URL（`src` 属性）/ 账号别名与昵称 / 任务卡片歌名等全部上游插值点

### 代码清理

- 删除成套死代码 `verify_account` / `login_status` / `transform_account_info`；前端重复定义的 `escapeHtml` / `formatSize` / `statusBadge` 收敛至全局 `app.js`；移除 `api.py` 未使用的导入；账号导出文件的版本号改走 `APP_VERSION` 配置

### 行为变更说明

1. 自动同步不再重试「同一歌单内」曾失败的歌曲；手动重试请用失败列表的「重试」或搜索页单点下载
2. 搜索下载与专辑下载共享失败记忆：搜索失败过的歌，专辑下载时也会被跳过（反之亦然）
3. 账号 Cookie 导出仅管理员可用；其余账号操作不受影响
4. 酷狗音乐为预留平台：不可添加账号，入口标注「预留」
5. 删除下载历史仍不会让歌曲重新下载（确认框已注明）

## 0.3.0（2026-08-23）

### 重大变更

- **多平台 Provider 架构**：重构 `core/providers/` 抽象层，引入 `MusicProvider` ABC、`registry.py` 工厂，并新增 `_proc.py` 子进程保护（Windows 作业对象 / Linux PDEATHSIG，「父进程死亡即关闭 API 服务」）
- **QQ 音乐平台完整接入**：新增 `core/providers/qq/`（`QqProvider` + client + bridge + 链接解析），注册到 `registry.py`；内置 qqmusic-api 二进制进程管理，Web「设置」页可配置端口、一键启停、`auto_start` 与自定义 API URL；账号校验、发现页（榜单/热门歌单/搜索/批量下载）、歌单同步均支持 QQ 平台
- **多平台歌单 Tab**：歌单管理页"发现"标签改为配置驱动的平台标签（当前"网易云 / QQ音乐"）；所有 `/api/discover/*` 与添加歌单请求按平台分流
- **歌单管理增强**：添加歌单弹窗增加平台下拉框，我的歌单列表每行显示平台徽章，各平台子标签状态（排行榜/热门歌单/搜索）独立记忆

### 功能

- 网易云 / QQ 音乐双平台账号管理、调度与下载（酷狗预留）
- 多账号调度策略：接力（fallback）/ 轮询（round_robin）、VIP 偏好过滤
- 单账号月额度 + 每自然小时下载上限管控（避免风控）
- APScheduler 多时间点 cron 定时同步，支持抖动延迟
- HTTP Range 断点续传 + 失败自动重试
- MP3（ID3v2）/ FLAC（Vorbis Comment）元数据写入，含封面、歌词、专辑信息
- Web「设置」页实时查看 API 服务状态（网易云 / QQ 音乐），支持端口配置、一键启停、`auto_start` 与自定义 API URL
- 排除关键字过滤（live/伴奏/remix 等），playlist/search 独立配置
- 发现页：官方排行榜、热门歌单、搜索、单曲/专辑批量下载
- 下载历史 + 失败重试
- 用户管理（管理员/普通用户角色）、账号 JSON 导入导出

### 已知限制

- QQ 音乐 API 服务端未提供歌词接口，下载时跳过歌词，不影响音频文件与封面写入
- QQ 品质映射：`lossless`/`hires` 均映射为 flac；`standard`/`higher`/`exhigh` 对应 mp3 128/320kbps

### 构建与运行脚本

- `build.py` / `build_win.bat` / `build_linux.sh` 重构：优先使用 `.venv` Python、清理旧产物、创建 `api/`、`downloads/` 占位目录
- `run_web.sh`：POSIX sh 兼容、pip 镜像回退、缺失时自动安装 `python3-venv`/`python3-pip`、Node 18+ 版本检测
- `run_web.bat`：CRLF 行尾 + 纯 ASCII，避免 cmd 代码页乱码与 `for /f` 解析 bug
- GitHub Actions 自动构建（Windows/Linux + Release），linux zip 用 `-C` 简化、增加 API 完整性校验

### 修复

- 第三方依赖漏包（如 Flask）根因定位与修复：打包显式使用 `.venv` 解释器
- 网易云 API 服务检测改用 `curl`，提升跨平台兼容性

### 文档

- README 更新为多平台架构说明并修正过时引用
- 新增 QQ 音乐平台接入方案、QQmusic API 调用说明、CHANGELOG（docs 目录）

### 说明

- docs 目录为本地维护，不纳入 Git 跟踪
