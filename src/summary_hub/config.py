"""Settings: paths, endpoints, model tiers and topics.

Values come from (lowest to highest priority): packaged defaults, a YAML file in
the config dir, then environment variables. API keys only ever come from env.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

import yaml

from .aon_signin.sso import SSOSettings


def _load_yaml(path: Path | None, default_name: str) -> dict:
    if path and path.is_file():
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    text = resources.files("summary_hub").joinpath("defaults", default_name).read_text(encoding="utf-8")
    return yaml.safe_load(text) or {}


@dataclass
class ModelRef:
    endpoint: str
    model: str
    max_tokens: int = 4000
    timeout_s: float = 120.0


@dataclass
class Settings:
    library_dir: Path          # finished notes (NAS "Finished")
    processing_dir: Path       # inbox + work area (NAS "Processing")
    data_dir: Path             # catalog db, cookies, logs (local disk, not SMB)
    endpoints: dict[str, str]
    keys: dict[str, str]
    tiers: dict[str, list[ModelRef]]
    topics: list[str]
    blocked_prefixes: list[str] = field(default_factory=list)
    daily_usd_max: float = 0.5
    prices: dict[str, list[float]] = field(default_factory=dict)
    short_max_seconds: int = 300
    inline_max_bytes: int = 2_500_000
    auto_skill_drafts: bool = True       # draft a skill when a course summary says it teaches a method
    skills_dir: Path | None = None       # skill library for `skill approve` (SUMMARY_HUB_SKILLS_DIR)
    obsidian_dir: Path | None = None     # vault folder for `obsidian sync` (SUMMARY_HUB_OBSIDIAN_DIR)
    automation: bool = True              # `serve` runs channel checks, ideas and the digest (SUMMARY_HUB_AUTOMATION=0 stops it)
    watch_every_hours: float = 6.0       # SUMMARY_HUB_WATCH_EVERY
    backup_keep: int = 7                 # SUMMARY_HUB_BACKUP_KEEP: daily catalog copies kept, 0 = off
    mcp_token: str = ""                  # SUMMARY_HUB_MCP_TOKEN: turns on the /mcp endpoint (bearer token, at least 24 characters)
    sophub_url: str = ""                 # SUMMARY_HUB_SOPHUB_URL, e.g. http://aon-server.local:8080
    sophub_token: str = ""               # SUMMARY_HUB_SOPHUB_TOKEN (SOP-Hub login token Joseph pastes in; never logged)
    sophub_workspace: str = ""           # SUMMARY_HUB_SOPHUB_WORKSPACE (name or id; empty = the only one)
    digest_hour: int = 7                 # SUMMARY_HUB_DIGEST_HOUR (0-23, container time); -1 = no daily digest
    sso: SSOSettings = field(default_factory=SSOSettings, repr=False)  # OIDC_*: single sign-on, off until set

    @property
    def key_file(self) -> Path:
        """AES-256-GCM key for the authenticator secret (S-2FA-2): next to auth.json, never inside it."""
        return self.data_dir / "signin.key"

    @property
    def work_dir(self) -> Path:
        return self.processing_dir / "_work"

    @property
    def catalog_path(self) -> Path:
        return self.data_dir / "catalog.sqlite"


def _int(v, default: int) -> int:
    v = (v or "").strip()
    return int(v) if v.lstrip("-").isdigit() else default


def load_settings(env: dict[str, str] | None = None) -> Settings:
    env = dict(os.environ if env is None else env)
    cfg_dir = Path(env["SUMMARY_HUB_CONFIG"]) if env.get("SUMMARY_HUB_CONFIG") else None
    models = _load_yaml(cfg_dir / "models.yaml" if cfg_dir else None, "models.yaml")
    topics = _load_yaml(cfg_dir / "topics.yaml" if cfg_dir else None, "topics.yaml")

    endpoints = dict(models.get("endpoints", {}))
    if env.get("OMNIROUTE_URL"):
        endpoints["omniroute"] = env["OMNIROUTE_URL"]
    if env.get("AIHUB_URL"):
        endpoints["aihub"] = env["AIHUB_URL"]

    blocked = [p.lower() for p in models.get("blocked_prefixes", [])]
    tiers: dict[str, list[ModelRef]] = {}
    for name, refs in (models.get("tiers") or {}).items():
        out = []
        for r in refs:
            ref = ModelRef(**r)
            if any(ref.model.lower().startswith(b) for b in blocked):
                raise ValueError(f"tier {name}: model {ref.model} is on the blocked list")
            out.append(ref)
        tiers[name] = out

    base = Path(env.get("SUMMARY_HUB_HOME", "."))
    return Settings(
        library_dir=Path(env.get("SUMMARY_HUB_LIBRARY", base / "library")),
        processing_dir=Path(env.get("SUMMARY_HUB_PROCESSING", base / "processing")),
        data_dir=Path(env.get("SUMMARY_HUB_DATA", base / "data")),
        endpoints=endpoints,
        keys={
            "omniroute": env.get("OMNIROUTE_API_KEY") or env.get("UC_OMNIROUTE_APIKEY", ""),
            "aihub": env.get("AIHUB_API_KEY") or env.get("UC_AI_HUB_PI_PASSWORD", ""),
        },
        tiers=tiers,
        topics=list(topics.get("topics", ["Other"])),
        blocked_prefixes=blocked,
        daily_usd_max=float(env.get("SUMMARY_HUB_DAILY_USD") or
                            (models.get("budget") or {}).get("daily_usd_max", 0.5)),
        prices={k.lower(): list(v) for k, v in (models.get("prices") or {}).items()},
        auto_skill_drafts=env.get("SUMMARY_HUB_AUTO_SKILLS", "1") != "0",
        skills_dir=Path(env["SUMMARY_HUB_SKILLS_DIR"]) if env.get("SUMMARY_HUB_SKILLS_DIR") else None,
        obsidian_dir=Path(env["SUMMARY_HUB_OBSIDIAN_DIR"]) if env.get("SUMMARY_HUB_OBSIDIAN_DIR") else None,
        automation=env.get("SUMMARY_HUB_AUTOMATION", "1") != "0",
        watch_every_hours=float(env.get("SUMMARY_HUB_WATCH_EVERY") or 6),
        backup_keep=_int(env.get("SUMMARY_HUB_BACKUP_KEEP"), 7),
        digest_hour=int(env.get("SUMMARY_HUB_DIGEST_HOUR") or 7),
        mcp_token=(env.get("SUMMARY_HUB_MCP_TOKEN") or "").strip(),
        sophub_url=(env.get("SUMMARY_HUB_SOPHUB_URL") or "").strip().rstrip("/"),
        sophub_token=(env.get("SUMMARY_HUB_SOPHUB_TOKEN") or "").strip(),
        sophub_workspace=(env.get("SUMMARY_HUB_SOPHUB_WORKSPACE") or "").strip(),
        sso=SSOSettings.from_env(env),
    )


def cost_usd(settings: Settings, model: str, usage: dict) -> float:
    """Cost of one call from its token usage. Longest matching price key wins."""
    name = (model or "").lower()
    keys = sorted((k for k in settings.prices if k in name), key=len, reverse=True)
    if not keys or not usage:
        return 0.0
    pin, pout = settings.prices[keys[0]]
    return (usage.get("prompt_tokens", 0) * pin + usage.get("completion_tokens", 0) * pout) / 1_000_000
