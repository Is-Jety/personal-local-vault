import http.client
import json
import socket
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol

from ..config import ensure_plain_path
from ..encoding import decode_json
from ..errors import PKVError
from ..ingest.storage import hash_stream

Message = dict[str, str]
ESTIMATOR = "utf8-byte-bound-v1"


@dataclass(frozen=True)
class Capabilities:
    adapter: str
    model: str
    artifact_sha256: str
    artifact_bytes: int
    quantization: str
    license: str
    context_tokens: int
    runtime: str

    def fingerprint(self):
        return asdict(self)


@dataclass(frozen=True)
class GenerationLimits:
    output_tokens: int
    timeout_seconds: float


@dataclass(frozen=True)
class ExtractionResult:
    content: str
    input_tokens: int
    output_tokens: int
    seconds: float
    reasoning_tokens: int = 0


class ProviderError(Exception):
    def __init__(self, reason, *, transient=False, input_tokens=None, output_tokens=None, reasoning_tokens=None):
        super().__init__(reason)
        self.reason = reason
        self.transient = transient
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.reasoning_tokens = reasoning_tokens


class InferenceProvider(Protocol):
    def capabilities(self) -> Capabilities: ...
    def count_tokens(self, messages: list[Message]) -> int: ...
    def check_ready(self) -> None: ...
    def extract(self, messages: list[Message], schema: dict, limits: GenerationLimits) -> ExtractionResult: ...


def estimate_tokens(messages):
    # UTF-8 bytes overestimate ordinary tokenizer work. The fixed allowance
    # covers message framing and the local inference template.
    return sum(len(message["content"].encode("utf-8")) for message in messages) + 64 + 12 * len(messages)


class NoModelProvider:
    def capabilities(self):
        return Capabilities("none", "none", "", 0, "", "", 0, "")

    def count_tokens(self, messages):
        return estimate_tokens(messages)

    def check_ready(self):
        raise PKVError("BACKEND_UNAVAILABLE", "The archive-only profile has no inference model.")

    def extract(self, messages, schema, limits):
        raise ProviderError("model_disabled")


class LocalHTTPProvider:
    """OpenAI-compatible structured output over literal IPv4 loopback."""

    def __init__(self, *, port, model, artifact: Path, context, quantization, license_name, runtime):
        self.port = port
        artifact = artifact.absolute()
        ensure_plain_path(artifact)
        if not artifact.is_file() or artifact.suffix.lower() != ".gguf":
            raise PKVError("NOT_FOUND", "Supply the installed GGUF artifact used by the local model.")
        if not 1 <= port <= 65535 or not 2048 <= context <= 32768:
            raise PKVError("INVALID_INPUT", "Choose a local port and a model context between 2048 and 32768.")
        before = artifact.stat()
        with artifact.open("rb") as handle:
            fingerprint, size = hash_stream(handle, before.st_size)
        after = artifact.stat()
        if size != after.st_size or before.st_mtime_ns != after.st_mtime_ns:
            raise PKVError("CONFLICT", "The local model artifact changed during identification.")
        self._capabilities = Capabilities(
            "loopback-openai-json-schema-v3-reasoning-none-no-penalty", model, fingerprint, size, quantization, license_name, context, runtime,
        )

    def capabilities(self):
        return self._capabilities

    def count_tokens(self, messages):
        return estimate_tokens(messages)

    def _request(self, path, payload=None, timeout=8):
        # No environment proxies, redirects, credentials, external hosts or tools.
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        deadline = time.monotonic() + timeout
        try:
            if payload is None:
                connection.request("GET", path)
            else:
                data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
                connection.request("POST", path, body=data, headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            if response.status != 200:
                raise ProviderError("runtime_http_" + str(response.status), transient=response.status in (408, 425, 429, 500, 502, 503, 504))
            limit = 1024**2
            chunks = bytearray()
            while len(chunks) <= limit:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ProviderError("runtime_timeout", transient=True)
                if connection.sock is not None:
                    connection.sock.settimeout(remaining)
                block = response.read1(min(65536, limit + 1 - len(chunks)))
                if not block:
                    break
                chunks.extend(block)
            if len(chunks) > limit:
                raise ProviderError("runtime_reply_limit")
            value = decode_json(chunks)
            if not isinstance(value, dict):
                raise ProviderError("runtime_reply_shape")
            return value
        except (TimeoutError, ConnectionError, socket.gaierror) as exc:
            raise ProviderError("runtime_connection", transient=True) from exc
        except (http.client.HTTPException, ValueError, RecursionError) as exc:
            raise ProviderError("runtime_reply_shape") from exc
        finally:
            connection.close()

    def check_ready(self):
        try:
            rows = self._request("/v1/models")["data"]
            if not any(isinstance(row, dict) and row.get("id") == self._capabilities.model for row in rows):
                raise KeyError
        except (ProviderError, KeyError, TypeError, OSError) as exc:
            raise PKVError("BACKEND_UNAVAILABLE", "The requested model is unavailable at the local runtime.") from exc

    def extract(self, messages, schema, limits):
        started = time.monotonic()
        model = self._capabilities.model
        response = self._request(
            "/v1/chat/completions",
            {
                "model": model, "messages": messages, "temperature": 0, "max_tokens": limits.output_tokens,
                "stream": False,
                # LM Studio ignores chat_template_kwargs here. This is its verified reasoning control.
                "reasoning_effort": "none",
                # The bundled model profile penalizes repeated tokens, which works against verbatim evidence.
                "presence_penalty": 0, "frequency_penalty": 0, "repeat_penalty": 1,
                "response_format": {
                    "type": "json_schema", "json_schema": {"name": "pkv_pilot_v1", "strict": True, "schema": schema},
                },
            },
            limits.timeout_seconds,
        )
        input_tokens = output_tokens = None
        try:
            usage = response["usage"]
            input_tokens = usage["prompt_tokens"]
            output_tokens = usage["completion_tokens"]
            if (
                type(input_tokens) is not int or input_tokens < 1
                or type(output_tokens) is not int or not 0 <= output_tokens <= limits.output_tokens
                or response["model"] != model
            ):
                raise ValueError
            choice, = response["choices"]
            message = choice["message"]
            reasoning_tokens = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
            if type(reasoning_tokens) is not int or reasoning_tokens < 0:
                raise ValueError
            counts = {"input_tokens": input_tokens, "output_tokens": output_tokens, "reasoning_tokens": reasoning_tokens}
            if message.get("tool_calls") or message.get("function_call"):
                raise ProviderError("unexpected_tool_call", **counts)
            # Only final content is ever a candidate. Reasoning text is neither parsed nor recorded.
            if reasoning_tokens or message.get("reasoning_content") or message.get("reasoning"):
                raise ProviderError("reasoning_not_disabled", **counts)
            if choice.get("finish_reason") == "length":
                raise ProviderError("output_truncated", **counts)
            if choice.get("finish_reason") != "stop" or not isinstance(message["content"], str):
                raise ValueError
            return ExtractionResult(message["content"], input_tokens, output_tokens, time.monotonic() - started, reasoning_tokens)
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise ProviderError("runtime_reply_shape") from exc
