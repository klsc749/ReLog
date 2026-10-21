import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path

import dspy


class BaseDspy:
	DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "config" / "llm_config.json"

	@classmethod
	def config_file(cls):
		return Path(os.environ.get("RELOG_LLM_CONFIG_PATH", cls.DEFAULT_CONFIG_PATH))

	@staticmethod
	def model_settings(config, temperature):
		provider = config["provider"]
		name = config["model_name"].lower()
		return {
			"configured_model": config["model_name"],
			"provider": provider,
			"endpoint_sha256": hashlib.sha256(config["api_base"].encode()).hexdigest(),
			"temperature": None if provider == "openrouter" and "gpt" in name else temperature,
			"max_tokens": 8192 if provider == "deepseek" and "deepseek" in name else 20000,
		}

	def __init__(
		self,
		model_name: str,
		cache: bool = False,
		temperature: float = 0.7,
		config_path: str | None = None,
		**kwargs,
	):
		self.model_name = model_name
		self.cache = cache
		self.config_path = Path(config_path) if config_path else self.config_file()
		api_config = self._load_config(model_name)
		settings = self.model_settings(api_config, temperature)
		self.settings = {"model_name": model_name, "cache": cache, **settings}
		self.temperature = settings["temperature"]
		self.max_tokens = settings["max_tokens"]
		self.llm = dspy.LM(
			model=settings["configured_model"],
			api_base=api_config["api_base"],
			api_key=api_config["api_key"],
			cache=cache,
			temperature=self.temperature,
			max_tokens=self.max_tokens,
		)
		self._post_init(**kwargs)

	@contextmanager
	def use_model(self):
		with dspy.context(lm=self.llm):
			yield

	def _load_config(self, model_name: str) -> dict:
		with open(self.config_path, "r") as f:
			config = json.load(f)

		if model_name not in config:
			available_models = ", ".join(config.keys())
			raise ValueError(
				f"Model '{model_name}' not found in config file. "
				f"Available models: {available_models}"
			)

		model_config = config[model_name]

		required_fields = ["model_name", "api_base", "api_key", "provider"]
		missing_fields = [f for f in required_fields if f not in model_config]

		if missing_fields:
			raise ValueError(
				f"Model configuration for '{model_name}' is incomplete. "
				f"Missing fields: {missing_fields}"
			)

		return model_config

	def _post_init(self, **kwargs):
		pass
