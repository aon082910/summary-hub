"""OmniRoute / AI-Hub client with per-tier fallback."""
from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass, field

import httpx

from .config import ModelRef, Settings

log = logging.getLogger(__name__)

class AIError(RuntimeError):
    pass


@dataclass
class AIResult:
    text: str
    model: str
    usage: dict = field(default_factory=dict)
    attempts: list[str] = field(default_factory=list)
    index: int = 0


class AIClient:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None):
        self.s = settings
        self._http = httpx.Client(transport=transport, timeout=120.0)

    def close(self) -> None:
        self._http.close()

    # -- helpers -------------------------------------------------------
    def _url(self, ref: ModelRef, path: str) -> str:
        base = self.s.endpoints.get(ref.endpoint)
        if not base:
            raise AIError(f"endpoint '{ref.endpoint}' not configured")
        return base.rstrip("/") + path

    def _headers(self, ref: ModelRef) -> dict[str, str]:
        key = self.s.keys.get(ref.endpoint, "")
        return {"Authorization": f"Bearer {key}"} if key else {}

    def _tier(self, tier: str) -> list[ModelRef]:
        refs = self.s.tiers.get(tier)
        if not refs:
            raise AIError(f"tier '{tier}' has no models")
        return refs

    # -- chat ------------------------------------------------------------
    def chat(self, tier: str, messages: list[dict], *, json_mode: bool = False,
             max_tokens: int | None = None, skip: int = 0) -> AIResult:
        attempts: list[str] = []
        for idx, ref in enumerate(self._tier(tier)):
            if idx < skip:
                continue
            if ref.endpoint == "local":
                continue
            body = {"model": ref.model, "messages": messages,
                    "max_tokens": max_tokens or ref.max_tokens}
            if json_mode and ref.model.startswith("deepseek/"):
                body["response_format"] = {"type": "json_object"}
            # Streamed, so slow but steady answers never hit the read timeout;
            # ref.timeout_s is the wait for the first byte and between chunks.
            body["stream"] = True
            body["stream_options"] = {"include_usage": True}
            try:
                with self._http.stream("POST", self._url(ref, "/chat/completions"), json=body,
                                       headers=self._headers(ref), timeout=ref.timeout_s) as r:
                    if r.status_code != 200:
                        r.read()
                        attempts.append(f"{ref.model}: HTTP {r.status_code}")
                        log.warning("tier %s: %s HTTP %s %s", tier, ref.model, r.status_code, r.text[:200])
                        continue  # any error: try the next model in the tier
                    if "text/event-stream" in r.headers.get("content-type", ""):
                        data = _collect_sse(r.iter_lines())
                    else:
                        r.read()
                        data = r.json()
            except (httpx.HTTPError, ValueError) as e:
                attempts.append(f"{ref.model}: {type(e).__name__}")
                log.warning("tier %s: %s failed: %s", tier, ref.model, e)
                continue
            text = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
            if not text.strip():
                attempts.append(f"{ref.model}: empty answer")
                continue
            used = data.get("model") or ref.model
            resolved = used.lower()
            if any(resolved.startswith(b) or f"/{b}" in f"/{resolved}" for b in self.s.blocked_prefixes):
                attempts.append(f"{ref.model}: answered by blocked model {used}")
                log.warning("tier %s: %s routed to blocked model %s; answer dropped", tier, ref.model, used)
                continue
            if ref.model.startswith("summary-") and used != ref.model:
                used = f"{ref.model}:{used}"
            return AIResult(text=text, model=used, usage=data.get("usage") or {},
                            attempts=attempts, index=idx)
        raise AIError(f"tier '{tier}': every model failed: {'; '.join(attempts)}")

    def chat_json(self, tier: str, messages: list[dict], **kw) -> tuple[dict, AIResult]:
        """Chat and parse a JSON object. Moves to the next model if the JSON is broken."""
        skip, errors = 0, []
        while skip < len(self._tier(tier)):
            res = self.chat(tier, messages, json_mode=True, skip=skip, **kw)
            try:
                return extract_json(res.text), res
            except ValueError as e:
                errors.append(f"{res.model}: {e}")
                log.warning("tier %s: bad JSON from %s (%d chars, %s completion tokens, ends %r)", tier, res.model,
                            len(res.text), (res.usage or {}).get("completion_tokens", "?"), res.text.strip()[-40:])
                skip = res.index + 1
        raise AIError(f"tier '{tier}': no valid JSON ({'; '.join(errors)})")

    # -- embeddings --------------------------------------------------------
    def embed(self, texts: list[str], *, tier: str = "embed",
              model: str | None = None) -> tuple[list[list[float]], str]:
        """Embed texts with the first model in the tier that answers.

        Vectors from different models cannot be compared, so callers that already
        have an index pass `model` to use only that model.
        """
        attempts: list[str] = []
        for ref in self._tier(tier):
            if ref.endpoint == "local" or (model and ref.model != model):
                continue
            try:
                r = self._http.post(self._url(ref, "/embeddings"), json={"model": ref.model, "input": texts},
                                    headers=self._headers(ref), timeout=ref.timeout_s)
            except httpx.HTTPError as e:
                attempts.append(f"{ref.model}: {type(e).__name__}")
                continue
            if r.status_code != 200:
                attempts.append(f"{ref.model}: HTTP {r.status_code}")
                log.warning("embed %s HTTP %s %s", ref.model, r.status_code, r.text[:200])
                continue
            try:
                data = sorted(r.json().get("data") or [], key=lambda d: d.get("index", 0))
                vecs = [d["embedding"] for d in data]
            except (ValueError, KeyError, TypeError):
                attempts.append(f"{ref.model}: bad answer")
                continue
            if len(vecs) != len(texts):
                attempts.append(f"{ref.model}: {len(vecs)} vectors for {len(texts)} texts")
                continue
            return vecs, ref.model
        raise AIError(f"tier '{tier}': every model failed: {'; '.join(attempts) or 'no matching model'}")

    # -- speech to text --------------------------------------------------
    def transcribe(self, audio: bytes, filename: str = "audio.wav", language: str = "en",
                   tier: str = "stt") -> AIResult:
        attempts: list[str] = []
        for ref in self._tier(tier):
            if ref.endpoint == "local":
                attempts.append(f"{ref.model}: local STT not built yet")
                continue
            # form fields must come before the file part (Cohere requires it)
            files = [("model", (None, ref.model)), ("language", (None, language)),
                     ("file", (filename, audio, "audio/wav"))]
            try:
                r = self._http.post(self._url(ref, "/audio/transcriptions"), files=files,
                                    headers=self._headers(ref), timeout=ref.timeout_s)
            except httpx.HTTPError as e:
                attempts.append(f"{ref.model}: {type(e).__name__}")
                continue
            if r.status_code != 200:
                attempts.append(f"{ref.model}: HTTP {r.status_code}")
                log.warning("stt %s HTTP %s %s", ref.model, r.status_code, r.text[:200])
                continue
            text = r.json().get("text", "")
            return AIResult(text=text.strip(), model=ref.model, attempts=attempts)
        raise AIError(f"tier '{tier}': every model failed: {'; '.join(attempts)}")


def _collect_sse(lines) -> dict:
    """Join an OpenAI-style SSE stream into one chat.completion-shaped dict."""
    parts: list[str] = []
    model, usage = "", {}
    for line in lines:
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        chunk = json.loads(payload)
        if chunk.get("error"):
            raise ValueError(f"stream error: {str(chunk['error'])[:200]}")
        model = chunk.get("model") or model
        usage = chunk.get("usage") or usage
        for ch in chunk.get("choices") or []:
            parts.append((ch.get("delta") or {}).get("content") or "")
    return {"model": model, "usage": usage, "choices": [{"message": {"content": "".join(parts)}}]}


def nonce() -> str:
    """Short random tag added to prompts so OmniRoute's response cache never replays another item's answer."""
    return uuid.uuid4().hex[:12]


_FENCE = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.S)


def extract_json(text: str) -> dict:
    text = text.strip()
    for candidate in (text, *(m.group(1) for m in _FENCE.finditer(text))):
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(text[start:end + 1])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    raise ValueError("no JSON object in answer")
