"""Client voor een lokale AI met een OpenAI-compatibele API.

Werkt met Ollama (``http://host:11434/v1``), LM Studio (``:1234/v1``), llama.cpp-server
(``:8080/v1``), vLLM en LocalAI: allemaal ondersteunen ze ``/chat/completions`` en ``/models``.
"""
import re
from typing import Any

import aiohttp

# Redeneermodellen (DeepSeek-R1, Qwen3, ...) zetten hun gedachtegang tussen <think>-tags.
THINK_RE = re.compile(r"<think>.*?(</think>|$)", re.DOTALL | re.IGNORECASE)


class AIError(Exception):
    """De AI gaf geen bruikbaar antwoord; de tekst is bedoeld voor het log en de beheerpagina."""


def strip_thinking(text: str) -> str:
    return THINK_RE.sub("", text).strip()


class LocalAI:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        model: str,
        *,
        api_key: str = "",
        timeout: int = 90,
        max_tokens: int = 800,
    ):
        self._session = session
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._headers = {"Accept": "application/json"}
        if api_key:
            self._headers["Authorization"] = f"Bearer {api_key}"
        self._timeout = timeout
        self._max_tokens = max_tokens

    async def _call(self, method: str, path: str, timeout: float, **kwargs) -> Any:
        try:
            async with self._session.request(
                method, f"{self.base_url}{path}", headers=self._headers,
                timeout=aiohttp.ClientTimeout(total=timeout), **kwargs,
            ) as resp:
                try:
                    data = await resp.json(content_type=None)
                except ValueError:
                    data = None
                if resp.status >= 400:
                    error = (data or {}).get("error") if isinstance(data, dict) else None
                    if isinstance(error, dict):
                        error = error.get("message")
                    raise AIError(f"AI gaf {resp.status}: {error or resp.reason}")
                return data
        except TimeoutError as exc:
            raise AIError(f"AI antwoordde niet binnen {timeout:g} s") from exc
        except aiohttp.ClientError as exc:
            raise AIError(f"AI niet bereikbaar: {exc}") from exc

    async def chat(self, messages: list[dict[str, str]]) -> str:
        data = await self._call(
            "POST", "/chat/completions", self._timeout,
            json={"model": self.model, "messages": messages, "max_tokens": self._max_tokens, "stream": False},
        )
        try:
            text = data["choices"][0]["message"]["content"] or ""
        except (TypeError, KeyError, IndexError) as exc:
            raise AIError("Onverwacht antwoord van de AI (geen choices[0].message.content)") from exc
        text = strip_thinking(text)
        if not text:
            raise AIError("De AI gaf een leeg antwoord")
        return text

    async def models(self) -> list[str]:
        data = await self._call("GET", "/models", 8)
        return sorted(m.get("id", "") for m in (data or {}).get("data", []) if isinstance(m, dict))
