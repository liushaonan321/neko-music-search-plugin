# N.E.K.O Music Request Plugin 工作流程与函数说明

本文档面向二次开发和维护者，说明插件内部函数职责、数据流和常见排查路径。文中尽量使用“音乐服务”“音源接口”等中性称呼，具体服务细节以源码实现为准。

## 总体流程

```text
用户文字/语音输入（包含明确歌名）
    ↓
N.E.K.O 识别明确点歌意图
    ↓
模型调用 play_music(song_name, singer)
    ↓
插件读取凭证并检索歌曲
    ↓
根据歌名/歌手打分选择候选曲目
    ↓
解析可播放音频 URL
    ↓
push_message(type="music_play_url") 推送播放器
    ↓
finish(reply=True) 让角色回复结果
```

## 入口与生命周期

### `_find_neko_bin_config()`

从当前 Python 解释器路径向上查找 N.E.K.O 的 `config` 目录；如果没有找到，会继续尝试常见的 Steam 安装路径。该函数用于定位凭证配置中心的密钥和加密凭证文件。

### `_load_netease_cookie_from_credential_center()`

读取凭证中心的加密 Cookie 文件，并使用 Fernet 密钥解密为 HTTP Cookie 字符串。读取失败、依赖缺失或文件不存在时返回空字符串，不抛出异常阻断插件启动。

### `NeteaseMusicPlugin.__init__(ctx)`

保存 SDK 上下文中的 logger，初始化 Cookie、健康状态和线程锁。这里不做网络请求，避免插件子进程刚启动时出现事件循环或网络依赖问题。

### `on_startup()`

插件启动生命周期。调用 `_resolve_cookie()` 加载凭证，只做本地同步读取，不立即访问外部网络。成功后返回 `Ok({"status": "ready"})`。

### `on_shutdown()`

插件关闭生命周期。仅记录关闭日志并返回停止状态。

### `on_reload()`

插件重载生命周期。重新调用 `_resolve_cookie()`，并将 `_cookie_verified` 置为 `False`，用于凭证更新后的热加载。

### `cookie_health_check()`

定时健康检查。它运行在 SDK 的 timer 线程中，因此保持同步实现，不使用 `aiohttp` 或 `asyncio`。当前只上报是否加载到 Cookie、是否完成过验证等轻量状态。

## 点歌主流程

### `play_music(song_name, singer="", **kwargs)`

插件主入口。负责参数校验、凭证解析、歌曲检索、候选选择、音频地址解析、播放器推送和最终回复。它要求 `song_name` 是明确歌名；`singer` 可以为空。

主要分支：

- 未提供歌名：返回友好提示，请用户补充想听的歌曲。
- 开启诊断模式：调用 `_finish_debug_hello()`，用于确认模型是否成功触发插件。
- 未找到歌曲：返回未找到提示。
- 找到歌曲但无可播放地址：返回权限、版权或凭证状态相关提示。
- 获取到音频地址：调用 `_push_music_player_message()` 推送播放器，并通过 `finish()` 返回摘要。

能力边界：

- “我想听海阔天空”这类包含明确歌名、但未指定歌手的请求可以尝试处理。
- “来一首适合晚上听的歌”这类开放式推荐请求不属于插件直接能力，应先由角色询问或决定具体歌曲后再调用插件。

### `_push_music_player_message(audio_url, song_name, artists, song_id)`

构造 `music_play_url` 消息并通过 SDK `push_message()` 推送给前端。消息数据包含歌曲名、歌手、音频 URL、歌曲 ID 和插件来源标记。前端收到该消息后负责创建播放器控件。

### `_finish_debug_hello(song_name, singer="")`

诊断入口。它不会访问音乐服务，只会写入桌面测试文件并返回成功消息，用来确认“用户输入 → 模型工具调用 → 插件 entry 执行”这条链路是否通畅。

### `_write_debug_hello_file(song_name, singer="")`

将诊断信息写到桌面文件。写入失败时返回错误说明，不影响主插件逻辑。

## 凭证与配置

### `_resolve_cookie()`

按优先级解析凭证：

1. 凭证配置中心。
2. 插件目录下的 `config.json`。
3. 空 Cookie。

读取到 Cookie 时只记录字段名，不记录完整值，避免日志泄露敏感信息。

### `_cookie_field_names(cookie)`

从 Cookie 字符串中提取字段名，用于安全日志输出。

### `_parse_cookie_header(cookie)`

将 Cookie 字符串解析为字典，供客户端风格请求补充设备字段和会话字段。

### `_build_cookie_header(values)`

将 Cookie 字典重新编码为 HTTP Header 字符串。

## 搜索与选曲

### `_search_song(song_name, singer, cookie)`

调用搜索接口并返回最合适的歌曲 ID、歌曲名和歌手名。该函数只负责检索和解析搜索结果，不负责播放。

### `_pick_best_song(songs, song_name, singer)`

从搜索结果列表中选出最接近的候选歌曲。未提供歌手时默认取第一个结果；提供歌手时调用 `_score_song()` 进行打分，减少同名歌、翻唱或错误版本误选。

### `_normalize_match_text(value)`

归一化文本用于匹配：转小写、去除常见括号内容、压缩空白等。

### `_score_song(song, song_name, singer)`

基于歌名和歌手匹配情况为候选歌曲打分。歌名完全匹配、歌名包含、歌手完全匹配、歌手部分匹配都会影响分数。

### `_artist_names(song)`

从搜索结果对象中提取歌手名列表，兼容不同接口字段。

### `_format_artists(song)`

将歌手名列表格式化为展示文本。

## 音频地址解析

### `_get_audio_url(song_id, cookie)`

统一音频地址解析入口。按顺序尝试多种解析方式，直到拿到可播放 URL。这样可以兼容不同账号状态、音质等级和接口可用性。

### `_get_audio_url_v1(song_id, headers)`

优先请求新版播放接口，尝试普通或更高等级音质。返回结果交给 `_extract_audio_url()` 统一解析。

### `_get_audio_url_android_eapi(song_id, cookie)`

使用客户端风格请求作为备用路径。该路径会构造设备字段、请求体并调用 `_encrypt_eapi()` 生成加密参数。

### `_get_audio_url_legacy(song_id, headers)`

旧接口兜底。当前只作为兼容路径保留。

### `_extract_audio_url(raw, song_id, api_name)`

从接口返回 JSON 中提取 URL，并过滤空值、错误码和不可播放结果。失败时返回空字符串，调用方继续尝试下一条路径。

### `_stable_android_device_id(music_u)`

基于账号 Cookie 中的关键字段生成稳定设备 ID，减少每次请求都变化导致的兼容问题。

### `_encrypt_eapi(uri, data)`

对客户端风格请求体做 AES 加密并返回十六进制参数。该函数只处理加密，不发起网络请求。

## 前端推送行为

插件后端只推送 `music_play_url` 数据，不直接操作 DOM。因此播放器 UI 属于宿主前端能力，不属于本插件仓库内的 Python 代码。兼容前端收到后应：

- 调用播放器分发函数。
- 避免文字点歌和插件推送重复生成播放器。
- 在语音模式下将播放器挂到可见聊天窗口区域。
- 通过播放器按钮控制暂停、继续和关闭。

如果宿主前端没有实现上述行为，插件仍可能返回播放地址和语音反馈，但聊天窗口不会稳定显示播放器。具体适配点见 [FRONTEND_COMPATIBILITY.md](FRONTEND_COMPATIBILITY.md)。

## 常见排查

- 插件中心显示未运行：检查 `plugin.toml` 是否无 BOM、entry 是否正确。
- 模型不调用插件：检查 `keywords`、`short_description` 和 `play_music` 描述。
- 能检索但不能播放：检查凭证是否有效、账号权限和目标曲目可用性。
- 有声音但无播放器：检查前端是否加载了最新 `music_ui.js`，必要时重启 N.E.K.O。
- 语音点歌无卡片：确认 `music_play_url` 是否进入前端，以及聊天窗口是否处于可见状态。

## 发布注意事项

- 真实 `config.json` 不应提交。
- 不应提交日志中的临时音频 URL。
- README 中只保留必要安装和使用说明，避免过多描述具体第三方服务细节。
- `plan.md` 属于开发过程记录，不建议作为公开项目文档发布。
