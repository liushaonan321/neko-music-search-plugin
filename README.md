# N.E.K.O Music Search Plugin

一个面向 N.E.K.O 的音乐搜索与聊天窗口播放插件。它适用于用户已经说出明确歌名的文字或语音点歌场景，可以自动检索目标曲目，解析可播放音频地址，并把播放器推送到聊天窗口中。

> 本项目仅用于个人学习、插件开发研究和本地自动化体验。请遵守相关平台服务条款、版权规则和当地法律法规，不要将本插件用于未授权的内容分发。

<details>
<summary>English Introduction</summary>

N.E.K.O Music Search Plugin is a local N.E.K.O plugin for music search and chat-window playback. It is designed for text or voice requests that include a specific song title. The plugin searches for the requested track, resolves a playable audio URL, and pushes an embedded player to the chat window.

This project is intended for personal learning, plugin development research, and local automation experiments only. Please respect platform terms, copyright rules, and applicable laws.

</details>

## 功能特性

- 支持包含明确歌名的文字点歌和语音点歌触发。
- 支持从 N.E.K.O 凭证配置中心读取登录凭证。
- 提供本地 `config.json` 作为备用配置方式。
- 根据歌名和可选歌手信息选择更接近的搜索结果。
- 通过 `music_play_url` 消息把播放器推送到聊天窗口。
- 支持插件重载时重新读取凭证。
- 提供定时健康状态上报，便于在插件中心观察运行状态。

## 重要兼容性说明

本仓库只包含 N.E.K.O 插件代码，不包含游戏本体的前端文件。插件后端会推送 `music_play_url` 消息，但“聊天窗口中出现可暂停/关闭的播放器”依赖 N.E.K.O 前端已经支持该消息类型。

如果你的 N.E.K.O 前端没有对应兼容逻辑，插件仍可能完成搜索和地址解析，但聊天窗口播放器可能不会出现，或在语音点歌时缺少可见控制按钮。相关宿主前端要求见 [docs/FRONTEND_COMPATIBILITY.md](docs/FRONTEND_COMPATIBILITY.md)。

## 运行要求

- 已安装并能运行 N.E.K.O。
- N.E.K.O 插件 SDK 版本兼容 `plugin.toml` 中的声明。
- 运行环境需要 `aiohttp` 和 `cryptography`；通常 N.E.K.O 自带运行环境已经包含。
- 如需访问需要登录状态的音源，需要在 N.E.K.O 凭证配置中心或本地配置中准备有效凭证。
- 如需聊天窗口播放器，需要 N.E.K.O 前端支持 `music_play_url` 播放器推送。

## 安装方式

1. 将本仓库目录复制到 N.E.K.O 用户插件目录：

   ```text
   C:\Users\<你的用户名>\Documents\N.E.K.O\plugins\netease_music
   ```

2. 确认目录结构类似：

   ```text
   netease_music/
   ├─ __init__.py
   ├─ plugin.toml
   └─ config.example.json
   ```

3. 推荐在 N.E.K.O 的凭证配置中心配置音乐服务登录凭证。

   如需临时使用本地配置，可复制 `config.example.json` 为 `config.json`，再填入自己的 Cookie。`config.json` 已被 `.gitignore` 忽略，请勿提交到公开仓库。

4. 确认你的 N.E.K.O 前端支持 `music_play_url` 播放器推送。若不支持，请参考 [前端兼容性说明](docs/FRONTEND_COMPATIBILITY.md) 进行适配。

5. 重启 N.E.K.O，或在插件中心重新加载插件。

6. 在聊天中尝试：

   ```text
   播放 Beyond 的海阔天空
   我想听海阔天空
   放一首暗杠的童话镇
   ```

## 使用说明

用户发出明确歌名的点歌请求后，N.E.K.O 的模型会根据 `plugin.toml` 和 `play_music` 的描述判断是否调用插件。插件会完成检索、选曲、音频地址解析和播放器推送，然后让角色给出简短反馈。

目前插件本身不负责开放式音乐推荐。例如“来一首适合晚上听的歌”这类没有具体歌名的请求，应先由角色继续询问或先在对话中确定歌曲，再调用插件播放。

如果聊天窗口中没有出现播放器，请检查：

- 插件中心是否显示插件已运行。
- 日志中是否出现 `music_play_url` 推送记录。
- 聊天窗口是否加载了最新前端资源，必要时重启 N.E.K.O。
- 凭证是否过期或缺失。

<details>
<summary>English Usage</summary>

After the user sends a request with a specific song title, N.E.K.O decides whether to call the plugin based on `plugin.toml` and the `play_music` entry description. The plugin searches for the track, selects the best candidate, resolves an audio URL, pushes a player event to the chat window, and returns a short assistant response.

The plugin itself does not provide open-ended music recommendations. Requests such as "play something suitable for the evening" should first be clarified or converted into a specific song choice before calling the plugin.

If no player appears in the chat window, check whether the plugin is running, whether `music_play_url` appears in the logs, whether the frontend resources are up to date, and whether the credential is valid.

</details>

## 配置说明

凭证读取优先级：

1. N.E.K.O 凭证配置中心。
2. 插件目录下的 `config.json`。
3. 无凭证模式。

`config.json` 示例：

```json
{
  "cookie": "MUSIC_U=your_music_cookie; NMTID=your_optional_token"
}
```

## 文档

更详细的函数说明和工作流程请见 [docs/PLUGIN_WORKFLOW.md](docs/PLUGIN_WORKFLOW.md)。

前端播放器兼容性说明请见 [docs/FRONTEND_COMPATIBILITY.md](docs/FRONTEND_COMPATIBILITY.md)。

## 安全说明

- 不要提交真实 Cookie、账号凭证或日志中的临时音频地址。
- 不要公开分享个人账号凭证。
- 本项目默认忽略 `config.json`、`plan.md` 和 Python 缓存文件。
- 本项目不附带任何音频内容，播放器仅使用运行时解析得到的临时地址。

## 开源协议

本项目使用 [MIT License](LICENSE)。
