import json
import logging
import os
from urllib.error import URLError
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)


class CoordinatorAgent:
    def __init__(self):
        self.base_url = os.getenv("OLLAMA_BASE_URL", "").rstrip("/")
        self.model = os.getenv("OLLAMA_MODEL", "qwen3")

    def write_brief(self, cycle):
        advisories = cycle.get("advisories", [])
        if cycle.get("forecasts"):
            forecast_summary = (
                f"{len(advisories)} zones have forecast demand above their recent rate."
            )
        else:
            forecast_summary = "Forecast unavailable for this window."
        fallback = (
            f"{cycle['accepted']} valid rides and {len(cycle['rejected'])} rejected records. "
            f"{forecast_summary} "
            "Dispatch suggestions are advisory."
        )
        if not self.base_url:
            return fallback, "rules"

        prompt = (
            "Write one short operator briefing using only these facts. "
            "Do not add recommendations beyond the advisory or invent data. "
            f"Facts: accepted={cycle['accepted']}, rejected={len(cycle['rejected'])}, "
            f"model={cycle.get('forecast_model')}, degraded={cycle.get('degraded', False)}, "
            f"advisories={advisories}, "
            f"escalations={cycle.get('escalations', [])}."
        )
        request = Request(
            f"{self.base_url}/api/generate",
            data=json.dumps({
                "model": self.model,
                "prompt": prompt,
                "stream": False,
            }).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=3) as response:
                result = json.load(response)
            if not isinstance(result, dict):
                return fallback, "rules"
            text = result.get("response", "")
            if not isinstance(text, str):
                return fallback, "rules"
            text = text.strip()
            return (text, f"ollama:{self.model}") if text else (fallback, "rules")
        except (URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as error:
            logger.warning("Coordinator LLM unavailable; using rules brief: %s", error)
            return fallback, "rules"
