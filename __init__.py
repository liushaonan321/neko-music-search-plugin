"""
网易云音乐点歌插件 (Netease Cloud Music Plugin)
==============================================

功能概述：
  - 监听用户语音/文本中的点歌意图，由 N.E.K.O. LLM 通过 Function Calling 触发
  - 自动从 N.E.K.O. 凭证配置中心读取并解密网易云 Cookie（零手动配置）
  - 调用网易云搜索接口，根据歌手名+歌曲名精确查找
  - 将音频外链通过 music_play_url 推送到聊天框前端播放
  - 调用 finish(reply=True) 让猫娘用语音反馈播放结果
  - 支持 reload 生命周期热更新 Cookie
  - 每 5 分钟通过 Timer 上报健康状态

规范说明（基于官方文档与示例验证）：
  - @lifecycle 支持 sync def 和 async def（官方 APIClientPlugin 示例用 async）
  - @plugin_entry 支持 sync def 和 async def（文档 Advanced Topics 明确说明）
  - @timer_interval handler 运行在独立线程，必须是同步 def，不能使用 aiohttp/asyncio
  - aiohttp 在游戏 bin 目录中存在，requests 不存在，必须用 aiohttp
  - 不使用 asyncio.create_task()（fire-and-forget 在 SDK 启动阶段不可靠）
"""

import asyncio
import hashlib
import json
import logging
import platform
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

import aiohttp

from plugin.sdk.plugin import (
    Err,
    NekoPluginBase,
    Ok,
    SdkError,
    lifecycle,
    neko_plugin,
    plugin_entry,
    timer_interval,
)

# ─────────────────────────────────────────────────────────────────────────────
# 常量定义
# ─────────────────────────────────────────────────────────────────────────────

_NETEASE_SEARCH_URL = "https://music.163.com/api/search/get/web"
_NETEASE_AUDIO_URL_TEMPLATE = "https://music.163.com/song/media/outer/url?id={song_id}.mp3"
_NETEASE_PLAYER_URL = "https://music.163.com/api/song/enhance/player/url"
_NETEASE_PLAYER_URL_V1 = "https://music.163.com/api/song/enhance/player/url/v1"
_NETEASE_EAPI_PLAYER_URL_V1 = (
    "https://interface.music.163.com/eapi/song/enhance/player/url/v1"
)
_NETEASE_USER_ACCOUNT_URL = "https://music.163.com/api/nuser/account/get"
_DEBUG_HELLO_ON_PLAY = False
_DEBUG_HELLO_FILENAME = "netease_music_helloworld.txt"
_SEARCH_LIMIT = "20"

_HEADERS_BASE = {
    "Referer": "https://music.163.com/",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
}

_REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=10)
_HEALTH_CHECK_INTERVAL_SECONDS = 300


# ─────────────────────────────────────────────────────────────────────────────
# 凭证中心解密
# ─────────────────────────────────────────────────────────────────────────────

def _find_neko_bin_config() -> Optional[Path]:
    """从 sys.executable 向上回溯，定位 N.E.K.O. 的 config 目录。"""
    try:
        candidate = Path(sys.executable).resolve().parent
        for _ in range(6):
            cfg = candidate / "config" / "netease_key.key"
            if cfg.exists():
                return candidate / "config"
            candidate = candidate.parent
    except Exception:
        pass

    neko_relative = Path("steamapps") / "common" / "n.e.k.o" / "resources" / "bin" / "config"
    common_roots: list[Path] = []
    if platform.system() == "Windows":
        for drive in "CDEFG":
            for stem in [
                Path(f"{drive}:\\Program Files (x86)\\Steam"),
                Path(f"{drive}:\\steam"),
                Path(f"{drive}:\\Steam"),
            ]:
                common_roots.append(stem / neko_relative)
    elif platform.system() == "Darwin":
        common_roots.append(
            Path.home() / "Library/Application Support/Steam" / neko_relative
        )

    for root in common_roots:
        if (root / "netease_key.key").exists():
            return root
    return None


def _load_netease_cookie_from_credential_center() -> str:
    """从 N.E.K.O. 凭证配置中心 Fernet 解密读取网易云 Cookie。"""
    config_dir = _find_neko_bin_config()
    if config_dir is None:
        return ""

    key_file = config_dir / "netease_key.key"
    cookie_file = config_dir / "netease_cookies.json"
    if not key_file.exists() or not cookie_file.exists():
        return ""

    try:
        bin_dir = str(config_dir.parent)
        if bin_dir and bin_dir not in sys.path:
            sys.path.insert(0, bin_dir)
        from cryptography.fernet import Fernet
        key = key_file.read_bytes().strip()
        ciphertext = cookie_file.read_bytes().strip()
        plaintext = Fernet(key).decrypt(ciphertext).decode("utf-8")
        cookie_dict: dict = json.loads(plaintext)
        return "; ".join(f"{k}={v}" for k, v in cookie_dict.items() if v)
    except ImportError:
        return ""
    except Exception:
        return ""


# ─────────────────────────────────────────────────────────────────────────────
# 插件主类
# ─────────────────────────────────────────────────────────────────────────────

@neko_plugin
class NeteaseMusicPlugin(NekoPluginBase):
    """
    网易云音乐点歌插件。
    Cookie 来源优先级：凭证配置中心 → config.json → 无 Cookie 模式。
    """

    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.logger = ctx.logger
        self.cookie: str = ""
        self._cookie_verified: bool = False
        # 线程锁：保护 cookie/verified，timer 线程与主线程共享
        self._cookie_lock = threading.Lock()
        
        self.logger.info("============== 网易云音乐插件加载 ==============")
        self.logger.info("插件实例已创建，使用系统默认的 logger。")

    # =========================================================================
    # 生命周期（async def，参考官方 APIClientPlugin / best-practices 示例）
    # =========================================================================

    @lifecycle(id="startup")
    async def on_startup(self, **_):
        """
        启动：加载 Cookie。
        注：为避免 Event loop is closed 错误，不在 startup 中发起网络验证。
        """
        self.logger.info(">>> 生命周期: startup 开始")
        self.cookie = self._resolve_cookie()

        if self.cookie:
            self.logger.info(">>> 已加载 Cookie，将推迟验证。")

        self.logger.info("✅ 网易云音乐插件已启动。")
        return Ok({"status": "ready"})
    
    @lifecycle(id="shutdown")
    async def on_shutdown(self, **_):
        """关闭时记录日志。"""
        self.logger.info(">>> 生命周期: shutdown 开始")
        self.logger.info("网易云音乐插件已关闭。")
        return Ok({"status": "stopped"})

    @lifecycle(id="reload")
    async def on_reload(self, **_):
        """重载时重新读取 Cookie（凭证中心更新后无需重启游戏）。"""
        self.logger.info(">>> 生命周期: reload 开始")
        new_cookie = self._resolve_cookie()
        with self._cookie_lock:
            self.cookie = new_cookie
            self._cookie_verified = False

        if self.cookie:
            self.logger.info(">>> 已重新加载 Cookie，将推迟验证。")

        self.logger.info("🔄 Cookie 已重新从凭证配置中心加载。")
        return Ok({"status": "reloaded"})

    # =========================================================================
    # 定时健康检查（sync def，timer 在独立线程运行，不能使用 aiohttp/asyncio）
    # =========================================================================

    @timer_interval(
        id="cookie_health_check",
        seconds=_HEALTH_CHECK_INTERVAL_SECONDS,
        name="Cookie 有效性检查",
        auto_start=True,
    )
    def cookie_health_check(self, **_):
        """
        每 5 分钟上报插件状态。
        timer 在独立线程运行，只读取内存状态，不做网络请求。
        """
        with self._cookie_lock:
            cookie_ok = bool(self.cookie)
            verified = self._cookie_verified

        status = "healthy" if cookie_ok else "no_cookie"
        if cookie_ok and verified:
            detail = "Cookie 已加载并通过验证"
        elif cookie_ok:
            detail = "Cookie 已加载，等待验证"
        else:
            detail = "⚠️ 未配置 Cookie，VIP 歌曲可能无法播放"

        self.report_status({
            "status": status,
            "cookie_loaded": cookie_ok,
            "cookie_verified": verified,
            "message": detail,
            "plugin_config_dir": str(self.config_dir),
            "credential_config_dir": str(_find_neko_bin_config() or ""),
            "sys_executable": sys.executable,
            "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        })
        return Ok({"healthy": cookie_ok})

    # =========================================================================
    # 工具入口点（async def，因为需要 await aiohttp 请求和 await self.finish()）
    # =========================================================================

    @plugin_entry(
        id="play_music",
        name="网易云点歌",
        description=(
            "搜索并播放一首用户明确指定歌名的歌曲。"
            "触发场景：用户说出具体歌名并要求点歌或播放，"
            "例如：'帮我点一首 Beyond 的海阔天空'、'我想听《海阔天空》'、'放一首暗杠的童话镇'。"
            "说明：song_name（歌名）为必填，singer（歌手名）为选填。"
            "如果用户没有说出具体歌名，只说风格、场景或泛化推荐需求，应先礼貌询问想听哪首歌，再调用此工具。"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "song_name": {
                    "type": "string",
                    "description": "要播放的歌曲名称，例如：海阔天空、童话镇、晴天",
                },
                "singer": {
                    "type": "string",
                    "description": (
                        "歌手或乐队名称，例如：Beyond、暗杠、五月天。"
                        "若用户未指定歌手，留空字符串即可。"
                    ),
                },
            },
            "required": ["song_name"],
        },
        llm_result_fields=["summary"],
        timeout=30.0,
    )
    async def play_music(self, song_name: str, singer: str = "", **kwargs):
        """点歌：搜索 → 推送播放器事件 → finish 让猫娘语音回复。"""
        self.logger.info(f">>> 触发点歌插件 entry_id: play_music. 参数: song_name='{song_name}', singer='{singer}'")

        if _DEBUG_HELLO_ON_PLAY:
            return await self._finish_debug_hello(song_name, singer)

        # 每次点歌都重读凭证中心，避免用户更新 Cookie 后插件进程仍拿旧值。
        refreshed_cookie = self._resolve_cookie()
        with self._cookie_lock:
            self.cookie = refreshed_cookie
            current_cookie = self.cookie

        keyword = f"{song_name} {singer}".strip() if singer else song_name
        self.logger.info(f"🎵 开始搜索歌曲: 「{keyword}」")

        try:
            song_id, song_name_found, artists = await self._search_song(
                song_name, singer, current_cookie
            )

            if song_id is None:
                self.logger.warning(f"未找到歌曲: {keyword}")
                hint = f"歌手为「{singer}」的「{song_name}」" if singer else f"「{keyword}」"
                return await self.finish(
                    data={
                        "summary": (
                            f"在网易云上没有找到{hint}，"
                            "换个关键词试试？或者告诉我完整的歌名和歌手名喵~"
                        )
                    },
                    reply=True,
                )

            self.logger.info(f"✅ 找到歌曲: 《{song_name_found}》- {artists} (ID: {song_id})")

            audio_url = await self._get_audio_url(song_id, current_cookie)
            if not audio_url:
                self.logger.warning(f"找到歌曲但没有可播放 URL: song_id={song_id}")
                return await self.finish(
                    data={
                        "summary": (
                            f"我找到了《{song_name_found}》（{artists}），"
                            "但网易云没有返回可播放地址，可能是会员、版权或当前账号权限限制。"
                        ),
                        "song_id": song_id,
                        "song_name": song_name_found,
                        "artists": artists,
                    },
                    reply=True,
                )

            self.logger.info("🎵 准备推送播放器消息")
            self._push_music_player_message(
                audio_url=audio_url,
                song_name=song_name_found,
                artists=artists,
                target_lanlan=kwargs.get("lanlan_name"),
            )
            self.logger.info("📤 播放器消息推送调用完成")

            self.logger.info("🏁 准备调用 finish 结束任务")
            return await self.finish(
                data={
                    "summary": (
                        f"已在网易云找到《{song_name_found}》（{artists}），"
                        "正在为你播放，请欣赏喵~"
                    ),
                    "song_id": song_id,
                    "song_name": song_name_found,
                    "artists": artists,
                    "player_pushed": True,
                },
                reply=True,
            )

        except aiohttp.ClientError as e:
            self.logger.error(f"🌐 网络请求失败: {e}")
            return await self.finish(
                data={"summary": "网络连接失败，暂时无法访问网易云，请稍后再试喵~"},
                reply=True,
            )
        except asyncio.TimeoutError:
            self.logger.error("⏱️ 网易云搜索超时")
            return await self.finish(
                data={"summary": "网易云响应超时，请稍后再试喵~"},
                reply=True,
            )
        except Exception as e:
            self.logger.error(f"❌ 未预期的错误: {e}", exc_info=True)
            return Err(SdkError(f"插件内部错误: {e}"))

    # =========================================================================
    # 内部辅助方法
    # =========================================================================

    def _push_music_player_message(
        self,
        audio_url: str,
        song_name: str,
        artists: str,
        target_lanlan: Optional[str] = None,
    ) -> None:
        """
        Push to the built-in music player path in static/app-websocket.js.

        The frontend listens for response.type === "music_play_url" and then
        calls window.dispatchMusicPlay({ name, artist, url }).
        """
        track_payload = {
            "url": audio_url,
            "name": song_name or "Netease Music",
            "artist": artists or "Unknown",
            "source": "netease_music",
        }
        content = audio_url
        description = f"♪ {track_payload['name']} - {track_payload['artist']}"

        push_kwargs = {
            "source": "netease_music",
            "message_type": "music_play_url",
            "description": description,
            "priority": 9,
            "content": content,
            "metadata": track_payload,
            "unsafe": False,
            "fast_mode": True,
        }
        if target_lanlan:
            push_kwargs["target_lanlan"] = target_lanlan

        try:
            self.push_message(**push_kwargs)
        except TypeError as e:
            self.logger.warning(f"music_play_url push kwargs fallback: {e}")
            self.push_message(
                source="netease_music",
                message_type="music_play_url",
                description=description,
                priority=9,
                content=content,
            )

    async def _finish_debug_hello(self, song_name: str, singer: str = ""):
        """
        诊断模式：确认 LLM/Agent 已经成功调用 play_music。
        开启时不访问网易云，避免把 API 调用链和播放链混在一起排查。
        """
        self.logger.info(">>> 诊断模式已开启：生成 helloworld 文本，不执行网易云搜索。")

        desktop_file = self._write_debug_hello_file(song_name, singer)
        pushed = False
        content = (
            "helloworld\n"
            f"song_name={song_name}\n"
            f"singer={singer or '(empty)'}\n"
            f"desktop_file={desktop_file or '(write failed)'}"
        )

        try:
            self.push_message(
                source="netease_music",
                message_type="text",
                description="网易云插件诊断",
                priority=5,
                content=content,
            )
            pushed = True
            self.logger.info("📤 诊断文本 push_message 调用完成")
        except Exception as e:
            self.logger.warning(f"⚠️ 诊断文本 push_message 失败: {e}")

        summary = (
            "网易云插件的 play_music 已经被成功触发，"
            "我已生成 helloworld 诊断文本。"
        )
        if desktop_file:
            summary += f" 桌面文件：{desktop_file}"
        elif pushed:
            summary += " 前端消息已推送。"
        else:
            summary += " 但桌面写入和前端推送都失败了，请查看插件日志。"

        return await self.finish(
            data={
                "summary": summary,
                "debug": True,
                "desktop_file": desktop_file,
                "push_message": pushed,
                "song_name": song_name,
                "singer": singer,
            },
            reply=True,
        )

    def _write_debug_hello_file(self, song_name: str, singer: str = "") -> str:
        """把诊断结果写到桌面，便于肉眼确认插件 entry 是否执行。"""
        try:
            desktop_dir = Path.home() / "Desktop"
            if not desktop_dir.exists():
                desktop_dir = Path.home()

            target = desktop_dir / _DEBUG_HELLO_FILENAME
            target.write_text(
                "\n".join(
                    [
                        "helloworld",
                        f"triggered_at={time.strftime('%Y-%m-%d %H:%M:%S')}",
                        f"song_name={song_name}",
                        f"singer={singer or '(empty)'}",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            self.logger.info(f"✅ 诊断文件已写入: {target}")
            return str(target)
        except Exception as e:
            self.logger.warning(f"⚠️ 写入诊断文件失败: {e}")
            return ""

    def _resolve_cookie(self) -> str:
        """
        按优先级解析 Cookie：
          1. 凭证配置中心（Fernet 解密）
          2. config.json 手动配置
          3. 空字符串（无 Cookie 模式）
        """
        credential_cookie = _load_netease_cookie_from_credential_center()
        if credential_cookie:
            self.logger.info(
                "✅ 已从凭证配置中心自动加载网易云 Cookie。"
                f"字段: {self._cookie_field_names(credential_cookie)}, "
                f"header_length={len(credential_cookie)}"
            )
            return credential_cookie

        config_file = self.config_dir / "config.json"
        if config_file.exists():
            try:
                with open(config_file, "r", encoding="utf-8-sig") as f:
                    cfg = json.load(f)
                manual_cookie = cfg.get("cookie", "").strip()
                if manual_cookie:
                    self.logger.info(
                        "✅ 已从 config.json 手动配置加载网易云 Cookie。"
                        f"字段: {self._cookie_field_names(manual_cookie)}, "
                        f"header_length={len(manual_cookie)}"
                    )
                    return manual_cookie
            except Exception as e:
                self.logger.warning(f"⚠️ 读取 config.json 失败: {e}")

        self.logger.warning(
            "⚠️ 未找到网易云 Cookie。"
            "请在「设置 → 主动搭话 → 凭证配置中心」中配置 MUSIC_U 和 NMTID，"
            "或在插件 config.json 中手动填写 cookie 字段。"
        )
        return ""

    def _cookie_field_names(self, cookie: str) -> str:
        names = []
        for part in cookie.split(";"):
            name = part.strip().split("=", 1)[0].strip()
            if name:
                names.append(name)
        return ", ".join(names) if names else "(empty)"

    async def _search_song(
        self, song_name: str, singer: str, cookie: str
    ) -> tuple[Optional[int], str, str]:
        """调用网易云搜索接口（aiohttp 异步），返回 (song_id, name, artists)。"""
        headers = {
            **_HEADERS_BASE,
            "Cookie": cookie,
            "Content-Type": "application/x-www-form-urlencoded",
        }
        keyword = f"{song_name} {singer}".strip() if singer else song_name
        form_data = {"s": keyword, "type": "1", "offset": "0", "limit": _SEARCH_LIMIT}

        async with aiohttp.ClientSession() as session:
            self.logger.debug(f"发送搜索请求到 {_NETEASE_SEARCH_URL}，关键词: {keyword}")
            async with session.post(
                _NETEASE_SEARCH_URL,
                data=form_data,
                headers=headers,
                timeout=_REQUEST_TIMEOUT,
            ) as resp:
                if resp.status != 200:
                    self.logger.warning(f"搜索接口返回非 200 状态码: {resp.status}")
                    return None, "", ""
                raw: dict = await resp.json(content_type=None)
                self.logger.debug(f"搜索接口返回成功, 数据: {str(raw)[:100]}...")

        songs: list = raw.get("result", {}).get("songs", [])
        if not songs:
            return None, "", ""

        song = self._pick_best_song(songs, song_name, singer)
        if song is None:
            self.logger.warning(
                f"搜索有结果但没有匹配指定歌手: song_name='{song_name}', singer='{singer}'"
            )
            return None, "", ""

        song_id: int = song.get("id")
        song_name_found: str = song.get("name", "")
        artists: str = self._format_artists(song)
        return song_id, song_name_found, artists

    def _pick_best_song(self, songs: list, song_name: str, singer: str) -> Optional[dict]:
        """从搜索结果中选择最接近用户指定歌名/歌手的歌曲，避免播到翻唱或同名歌。"""
        if not singer:
            return songs[0]

        ranked: list[tuple[int, dict]] = []
        for song in songs:
            score = self._score_song(song, song_name, singer)
            if score > 0:
                ranked.append((score, song))

        if not ranked:
            return None

        ranked.sort(key=lambda item: item[0], reverse=True)
        return ranked[0][1]

    def _normalize_match_text(self, value: str) -> str:
        text = str(value or "").strip().lower()
        for left, right in [("（", "）"), ("(", ")"), ("[", "]"), ("【", "】")]:
            while left in text and right in text:
                start = text.find(left)
                end = text.find(right, start + len(left))
                if end < 0:
                    break
                text = (text[:start] + text[end + len(right):]).strip()
        return "".join(text.split())

    def _score_song(self, song: dict, song_name: str, singer: str) -> int:
        song_title = str(song.get("name", "")).strip()
        artist_names = self._artist_names(song)

        wanted_title = self._normalize_match_text(song_name)
        candidate_title = self._normalize_match_text(song_title)
        if wanted_title:
            if candidate_title == wanted_title:
                score = 120
            elif wanted_title in candidate_title:
                score = 80
            elif candidate_title and candidate_title in wanted_title:
                score = 40
            else:
                return 0
        else:
            score = 0

        if any(artist == singer for artist in artist_names):
            score += 100
        else:
            return 0

        lower_title = song_title.lower()
        if any(token in lower_title for token in ["cover", "翻唱", "原唱", "钢琴", "纯音乐", "dj"]):
            score -= 30

        return score

    def _artist_names(self, song: dict) -> list[str]:
        artists = song.get("artists") or song.get("ar") or []
        return [str(ar.get("name", "")).strip() for ar in artists if ar.get("name")]

    def _format_artists(self, song: dict) -> str:
        return " & ".join(self._artist_names(song))

    async def _get_audio_url(self, song_id: int, cookie: str) -> str:
        """通过网易云播放接口获取真实音频 URL。"""
        headers = {
            **_HEADERS_BASE,
            "Cookie": cookie,
        }
        audio_url = await self._get_audio_url_v1(song_id, headers)
        if audio_url:
            return audio_url

        audio_url = await self._get_audio_url_android_eapi(song_id, cookie)
        if audio_url:
            return audio_url

        self.logger.info(f"v1 播放 URL 不可用，尝试旧版播放接口: song_id={song_id}")
        return await self._get_audio_url_legacy(song_id, headers)

    async def _get_audio_url_v1(self, song_id: int, headers: dict) -> str:
        """优先使用新版播放接口，支持 standard/exhigh/lossless 等 level。"""
        params = {
            "ids": f"[{song_id}]",
            "level": "standard",
            "encodeType": "mp3",
        }

        async with aiohttp.ClientSession() as session:
            self.logger.debug(f"请求 v1 播放 URL: song_id={song_id}")
            async with session.get(
                _NETEASE_PLAYER_URL_V1,
                params=params,
                headers=headers,
                timeout=_REQUEST_TIMEOUT,
            ) as resp:
                if resp.status != 200:
                    self.logger.warning(f"v1 播放 URL 接口返回非 200 状态码: {resp.status}")
                    return ""
                raw: dict = await resp.json(content_type=None)

        return self._extract_audio_url(raw, song_id, "v1")

    async def _get_audio_url_android_eapi(self, song_id: int, cookie: str) -> str:
        """
        使用网易云 Android 客户端风格的 eapi 请求普通音质播放 URL。
        这个通道能覆盖部分网页可播、web/PC 接口返回 -110 的曲目。
        """
        cookie_map = self._parse_cookie_header(cookie)
        music_u = cookie_map.get("MUSIC_U", "")
        if not music_u:
            self.logger.info("跳过 Android eapi 播放 URL：Cookie 中没有 MUSIC_U")
            return ""

        device_id = cookie_map.get("sDeviceId") or self._stable_android_device_id(music_u)
        now_seconds = str(int(time.time()))
        header = {
            "osver": "14",
            "deviceId": device_id,
            "os": "android",
            "appver": "8.20.20.231215173437",
            "versioncode": "140",
            "mobilename": "",
            "buildver": now_seconds,
            "resolution": "1920x1080",
            "__csrf": cookie_map.get("__csrf", ""),
            "channel": "xiaomi",
            "requestId": f"{now_seconds}_0001",
            "MUSIC_U": music_u,
        }
        data = {
            "ids": f"[{song_id}]",
            "level": "standard",
            "encodeType": "flac",
            "header": header,
        }

        try:
            encrypted = self._encrypt_eapi(
                "/api/song/enhance/player/url/v1",
                data,
            )
        except Exception as e:
            self.logger.warning(f"Android eapi 加密失败: {e}")
            return ""

        headers = {
            "Referer": "https://music.163.com",
            "User-Agent": (
                "NeteaseMusic/9.1.65.240927161425(9001065);"
                "Dalvik/2.1.0 (Linux; U; Android 14; 23013RK75C "
                "Build/UKQ1.230804.001)"
            ),
            "Cookie": self._build_cookie_header(header),
            "Content-Type": "application/x-www-form-urlencoded",
        }

        async with aiohttp.ClientSession() as session:
            self.logger.debug(f"请求 Android eapi 播放 URL: song_id={song_id}")
            async with session.post(
                _NETEASE_EAPI_PLAYER_URL_V1,
                data={"params": encrypted},
                headers=headers,
                timeout=_REQUEST_TIMEOUT,
            ) as resp:
                if resp.status != 200:
                    self.logger.warning(
                        f"Android eapi 播放 URL 接口返回非 200 状态码: {resp.status}"
                    )
                    return ""
                raw: dict = await resp.json(content_type=None)

        return self._extract_audio_url(raw, song_id, "android_eapi")

    async def _get_audio_url_legacy(self, song_id: int, headers: dict) -> str:
        """旧版 br 接口兜底。"""
        params = {
            "id": str(song_id),
            "ids": f"[{song_id}]",
            "br": "320000",
        }

        async with aiohttp.ClientSession() as session:
            self.logger.debug(f"请求播放 URL: song_id={song_id}")
            async with session.get(
                _NETEASE_PLAYER_URL,
                params=params,
                headers=headers,
                timeout=_REQUEST_TIMEOUT,
            ) as resp:
                if resp.status != 200:
                    self.logger.warning(f"播放 URL 接口返回非 200 状态码: {resp.status}")
                    return ""
                raw: dict = await resp.json(content_type=None)

        return self._extract_audio_url(raw, song_id, "legacy")

    def _extract_audio_url(self, raw: dict, song_id: int, api_name: str) -> str:
        data = raw.get("data") or []
        if not data:
            return ""

        first = data[0]
        audio_url = first.get("url") or ""
        if not audio_url:
            self.logger.warning(
                f"{api_name} 播放 URL 为空: "
                f"song_id={song_id}, code={first.get('code')}, fee={first.get('fee')}, "
                f"payed={first.get('payed')}"
            )
            return ""

        self.logger.info(
            f"{api_name} audio url ok: "
            f"song_id={song_id}, code={first.get('code')}, fee={first.get('fee')}, "
            f"payed={first.get('payed')}, br={first.get('br')}, type={first.get('type')}"
        )
        return audio_url

    def _parse_cookie_header(self, cookie: str) -> dict[str, str]:
        cookie_map: dict[str, str] = {}
        for part in cookie.split(";"):
            key, sep, value = part.strip().partition("=")
            if key and sep:
                cookie_map[key] = value
        return cookie_map

    def _build_cookie_header(self, values: dict[str, str]) -> str:
        return "; ".join(
            f"{quote(str(key), safe='')}={quote(str(value), safe='')}"
            for key, value in values.items()
        )

    def _stable_android_device_id(self, music_u: str) -> str:
        digest = hashlib.sha1(music_u.encode("utf-8")).hexdigest()
        return f"YD-{digest[:32]}"

    def _encrypt_eapi(self, uri: str, data: dict) -> str:
        from cryptography.hazmat.primitives import padding
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        digest = hashlib.md5(
            f"nobody{uri}use{text}md5forencrypt".encode("utf-8")
        ).hexdigest()
        payload = f"{uri}-36cd479b6b5-{text}-36cd479b6b5-{digest}"

        padder = padding.PKCS7(128).padder()
        padded = padder.update(payload.encode("utf-8")) + padder.finalize()
        cipher = Cipher(
            algorithms.AES(b"e82ckenh8dichen8"),
            modes.ECB(),
        )
        encryptor = cipher.encryptor()
        encrypted = encryptor.update(padded) + encryptor.finalize()
        return encrypted.hex().upper()

