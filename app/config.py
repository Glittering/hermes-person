"""配置加载：从 ~/.hermes/.env 与 ~/.hermes/config.yaml 读取。

- 不写死、不打印任何密钥；进程环境变量 > .env 文件。
- HERMES_HOME 默认 ~/.hermes，可用环境变量覆盖（测试用临时目录注入）。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent

DEFAULT_SESSION_ID = "hermes-person-web"  # D1
DEFAULT_APP_HOST = "127.0.0.1"
DEFAULT_APP_PORT = 8790
DEFAULT_TTS_VOICE = "zh-CN-XiaoxuanNeural"  # D5：edge_tts 直连，与 cute 脚本同音色
DEFAULT_STT_MODEL = "small"  # P6.13：口语中文识别从 base 升到 small（项目内直连 faster-whisper，不改 Hermes 全局配置）
DEFAULT_STT_BEAM_SIZE = 3  # P6.13：beam 3 比 5 快 ~0.1–0.2s，噪声样本准确率持平
DEFAULT_STT_ENGINE = "faster_whisper"  # P6.15：默认仍是 faster-whisper small；tinyasr/auto 可选
STT_ENGINE_CHOICES = ("faster_whisper", "tinyasr", "auto")
DEFAULT_TINYASR_BEAM = 4  # P6.14 基准：beam4 与 beam1 CER 相同，beam4 更稳


def normalize_stt_engine(value: object) -> str | None:
    """归一 STT 引擎名：小写、连字符转下划线；不在白名单返回 None。"""
    raw = str(value or "").strip().lower().replace("-", "_")
    return raw if raw in STT_ENGINE_CHOICES else None


def parse_env_file(path: Path) -> dict[str, str]:
    """解析 KEY=VALUE 形式的 .env（忽略注释/空行，去掉成对引号）。"""
    out: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            out[key] = value
    return out


def _load_yaml(path: Path) -> dict:
    try:
        import yaml
    except ImportError:  # pragma: no cover - Hermes venv 已装 PyYAML
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _as_float(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


@dataclass
class Settings:
    hermes_home: Path
    api_host: str = "127.0.0.1"
    api_port: int = 8642
    api_key: str = ""
    session_id: str = DEFAULT_SESSION_ID
    # TTS（Hermes config.yaml 的 tts 段）
    tts_provider: str = "cute"
    tts_command: str | None = None
    tts_command_timeout: float = 30.0
    tts_voice: str = DEFAULT_TTS_VOICE
    # STT（P2 用；P6.13 默认 faster-whisper small + 项目级覆盖）
    stt_provider: str = "local"
    stt_language: str = "zh"
    stt_model: str = DEFAULT_STT_MODEL
    stt_beam_size: int = DEFAULT_STT_BEAM_SIZE
    stt_cpu_threads: int = 0
    stt_engine: str = DEFAULT_STT_ENGINE
    stt_tinyasr_dir: Path = field(default_factory=lambda: APP_DIR / "cache" / "tinyasr")
    stt_tinyasr_beam: int = DEFAULT_TINYASR_BEAM
    # 本地服务
    app_host: str = DEFAULT_APP_HOST
    app_port: int = DEFAULT_APP_PORT
    cache_dir: Path = field(default=APP_DIR / "cache")

    @property
    def api_url(self) -> str:
        return f"http://{self.api_host}:{self.api_port}"

    @property
    def tts_cache_dir(self) -> Path:
        return self.cache_dir / "tts"


def load_settings(hermes_home: str | os.PathLike | None = None) -> Settings:
    if hermes_home is not None:
        home = Path(hermes_home).expanduser()
    else:
        home = Path(os.environ.get("HERMES_HOME") or "~/.hermes").expanduser()

    env = parse_env_file(home / ".env")
    cfg = _load_yaml(home / "config.yaml")

    def env_get(*keys: str, default: str = "") -> str:
        for k in keys:  # 进程环境优先
            v = os.environ.get(k)
            if v:
                return v
        for k in keys:
            v = env.get(k)
            if v:
                return v
        return default

    host = env_get("HERMES_API_HOST", "API_SERVER_HOST", default="127.0.0.1")
    try:
        port = int(env_get("HERMES_API_PORT", "API_SERVER_PORT", default="8642"))
    except ValueError:
        port = 8642
    api_key = env_get("HERMES_API_KEY", "API_SERVER_KEY", default="")

    tts = cfg.get("tts") if isinstance(cfg.get("tts"), dict) else {}
    tts_provider = str(tts.get("provider") or "cute")
    providers = tts.get("providers") if isinstance(tts.get("providers"), dict) else {}
    provider_cfg = providers.get(tts_provider) if isinstance(providers.get(tts_provider), dict) else {}
    tts_command = provider_cfg.get("command") or None
    tts_timeout = _as_float(provider_cfg.get("timeout"), 30.0)

    stt = cfg.get("stt") if isinstance(cfg.get("stt"), dict) else {}

    def env_int(default: int, *keys: str, minimum: int = 0) -> int:
        raw = env_get(*keys, default=str(default))
        try:
            return max(minimum, int(str(raw).strip()))
        except (TypeError, ValueError):
            return default

    def env_positive_int(default: int, *keys: str) -> int:
        raw = env_get(*keys, default=str(default))
        try:
            value = int(str(raw).strip())
        except (TypeError, ValueError):
            return default
        return value if value >= 1 else default

    stt_model = str(env_get("HERMES_PERSON_STT_MODEL", default=DEFAULT_STT_MODEL)).strip() or DEFAULT_STT_MODEL
    stt_engine = normalize_stt_engine(env_get("HERMES_PERSON_STT_ENGINE", default=DEFAULT_STT_ENGINE)) or DEFAULT_STT_ENGINE
    raw_tiny_dir = str(env_get("HERMES_PERSON_TINYASR_DIR", default="")).strip()
    tinyasr_dir = Path(raw_tiny_dir).expanduser() if raw_tiny_dir else APP_DIR / "cache" / "tinyasr"

    return Settings(
        hermes_home=home,
        api_host=str(host),
        api_port=port,
        api_key=str(api_key),
        tts_provider=tts_provider,
        tts_command=str(tts_command) if tts_command else None,
        tts_command_timeout=tts_timeout,
        tts_voice=env_get("HERMES_TTS_VOICE", default=DEFAULT_TTS_VOICE),
        stt_provider=str(stt.get("provider") or "local"),
        stt_language=str(stt.get("language") or "zh"),
        stt_model=stt_model,
        stt_beam_size=env_int(DEFAULT_STT_BEAM_SIZE, "HERMES_PERSON_STT_BEAM", minimum=1),
        stt_cpu_threads=env_int(0, "HERMES_PERSON_STT_THREADS", minimum=0),
        stt_engine=stt_engine,
        stt_tinyasr_dir=tinyasr_dir,
        stt_tinyasr_beam=env_positive_int(DEFAULT_TINYASR_BEAM, "HERMES_PERSON_TINYASR_BEAM"),
        app_host=os.environ.get("HERMES_PERSON_HOST", DEFAULT_APP_HOST),
        app_port=int(os.environ.get("HERMES_PERSON_PORT", DEFAULT_APP_PORT)),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """进程级单例；测试要换配置时直接调 load_settings(tmp) 或 get_settings.cache_clear()。"""
    return load_settings()
