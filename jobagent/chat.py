"""One turn of the job-search agent: check the request, check the spending limits, ask Claude.

    POST /api/agent/   {"messages": [...]}  ->  {"content": [...], "stop_reason": "..."}

The browser keeps the conversation and runs the tools; this endpoint relays one model call at a
time. Everything that costs money is fixed here: model, system prompt, tools, output cap. The
request may carry only user and assistant turns made of text, tool calls, tool results and the
model's own thinking blocks, within size limits.
"""
from __future__ import annotations

import hmac
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol

from .prompt import MODEL, TOOLS, for_region

# Streamed requests send tool inputs as they are generated. The API then leaves validating them to
# us: the page checks every input against the board before using it.
def _streaming(tools: list[dict]) -> list[dict]:
    return [{**tool, "eager_input_streaming": True} for tool in tools]


STREAMING_TOOLS = _streaming(TOOLS)

log = logging.getLogger(__name__)

MAX_BODY = 200 * 1024
MAX_MESSAGES = 60
MAX_USER_TEXT = 4000
MAX_TOOL_RESULT = 40000  # a CV plus a shortlist of roles
MAX_OUTPUT_TOKENS = 4096  # thinking counts towards this, so leave room above the reply itself
ALLOWED_BLOCKS = {
    "user": {"text", "tool_result"},
    "assistant": {"text", "tool_use", "thinking", "redacted_thinking"},
}
ORIGIN_HEADER = "x-origin-verify"


@dataclass(frozen=True)
class Limits:
    per_ip_per_day: int = 200
    site_per_day: int = 4000


@dataclass(frozen=True)
class Config:
    site_origin: str
    origin_secret: str = ""  # CloudFront's header; empty when running locally
    limits: Limits = Limits()
    region: str = "uk"


class Quota(Protocol):
    def take(self, key: str, limit: int, day: str) -> bool:
        """Count one request against `key` for `day`; False once `limit` is reached."""


class MemoryQuota:
    def __init__(self):
        self.counts: dict[tuple[str, str], int] = {}

    def take(self, key: str, limit: int, day: str) -> bool:
        used = self.counts.get((key, day), 0)
        if used >= limit:
            return False
        self.counts[(key, day)] = used + 1
        return True


class DynamoQuota:
    """Daily counters in DynamoDB, one item per key and day, expiring two days later."""

    def __init__(self, table_name: str, table=None):
        if table is None:
            import boto3  # provided by the Lambda runtime

            table = boto3.resource("dynamodb").Table(table_name)
        self.table = table

    def take(self, key: str, limit: int, day: str) -> bool:
        from botocore.exceptions import ClientError

        expires = int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()) + 2 * 86400
        try:
            self.table.update_item(
                Key={"k": f"{key}#{day}"},
                UpdateExpression="ADD n :one SET expires_at = :exp",
                ConditionExpression="attribute_not_exists(n) OR n < :limit",
                ExpressionAttributeValues={":one": 1, ":limit": limit, ":exp": expires},
            )
            return True
        except ClientError as error:
            if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise


@dataclass
class Reply:
    status: int
    body: dict


class BadRequest(ValueError):
    pass


class Unavailable(Exception):
    """The model cannot be called at all: the SDK or its credentials are missing."""


NOT_SET_UP = "the assistant is not set up here"


def _no_credentials(error: TypeError) -> bool:
    # with no key, token or profile the SDK raises a TypeError when asked to send
    return "authentication" in str(error)


def validate(body: bytes) -> list[dict]:
    if len(body) > MAX_BODY:
        raise BadRequest("conversation too long")
    try:
        data = json.loads(body or b"{}")
    except ValueError as error:
        raise BadRequest("body is not JSON") from error
    messages = data.get("messages") if isinstance(data, dict) else None
    if not isinstance(messages, list) or not messages:
        raise BadRequest("messages must be a non-empty list")
    if len(messages) > MAX_MESSAGES:
        raise BadRequest("conversation too long")
    if messages[0].get("role") != "user" or messages[-1].get("role") != "user":
        raise BadRequest("conversation must start and end with the person")

    clean = []
    for message in messages:
        role = message.get("role") if isinstance(message, dict) else None
        if role not in ALLOWED_BLOCKS:
            raise BadRequest("unknown role")
        content = message.get("content")
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        if not isinstance(content, list) or not content:
            raise BadRequest("message content must be text or a list of blocks")
        for block in content:
            kind = block.get("type") if isinstance(block, dict) else None
            if kind not in ALLOWED_BLOCKS[role]:
                raise BadRequest(f"{kind} blocks are not allowed in {role} messages")
            if role == "user" and kind == "text" and len(str(block.get("text", ""))) > MAX_USER_TEXT:
                raise BadRequest("message too long")
            if kind == "tool_result" and len(json.dumps(block.get("content", ""))) > MAX_TOOL_RESULT:
                raise BadRequest("tool result too long")
        # passed through exactly as received: thinking blocks must come back unchanged
        clean.append({"role": role, "content": content})
    return clean


# Judging a CV against a shortlist of roles is worth more thought than chat and simple searches.
CAREFUL_TOOLS = {"find_cv_matches"}


def effort_for(messages: list[dict]) -> str:
    """'medium' when this turn answers a careful tool's call, else 'low'."""
    if len(messages) < 2 or messages[-2].get("role") != "assistant":
        return "low"
    answered = {
        block.get("tool_use_id")
        for block in messages[-1]["content"]
        if isinstance(block, dict) and block.get("type") == "tool_result"
    }
    careful = any(
        block.get("type") == "tool_use" and block.get("id") in answered and block.get("name") in CAREFUL_TOOLS
        for block in messages[-2]["content"]
        if isinstance(block, dict)
    )
    return "medium" if careful else "low"


class Agent:
    def __init__(self, config: Config, quota: Quota, client=None, today=None):
        self.config = config
        self.quota = quota
        self._client = client
        self.system, self.tools = for_region(config.region)
        self.streaming_tools = STREAMING_TOOLS if self.tools is TOOLS else _streaming(self.tools)
        # each edition counts against its own daily limits
        self._quota_prefix = "" if config.region == "uk" else f"{config.region}:"
        self._today = today or (lambda: datetime.now(timezone.utc).strftime("%Y-%m-%d"))

    @property
    def client(self):
        if self._client is None:
            import anthropic

            # a chat turn should be quick; one retry covers a dropped connection
            self._client = anthropic.Anthropic(timeout=25.0, max_retries=1)
        return self._client

    def _connect(self):
        """The SDK and a client for it, or Unavailable."""
        try:
            import anthropic

            return anthropic, self.client
        except Exception as error:  # noqa: BLE001 - not installed, or its settings are unusable
            log.error("the model cannot be used: %s", error)
            raise Unavailable from error

    def handle(self, method: str, headers: dict[str, str], body: bytes, ip: str) -> Reply:
        admitted = self.admit(method, headers, body, ip)
        if isinstance(admitted, Reply):
            return admitted
        return self._ask(admitted, effort_for(admitted))

    def admit(self, method: str, headers: dict[str, str], body: bytes, ip: str) -> "Reply | list[dict]":
        """Every check before money is spent: where the request came from, what it contains and
        today's limits. Returns the conversation to send, or the reply refusing it."""
        if self.config.origin_secret and not hmac.compare_digest(
            headers.get(ORIGIN_HEADER, ""), self.config.origin_secret
        ):
            return Reply(403, {"error": "forbidden"})
        if method != "POST":
            return Reply(405, {"error": "method not allowed"})
        # only the site's own pages may spend the budget
        if headers.get("origin") != self.config.site_origin:
            return Reply(403, {"error": "forbidden"})
        try:
            messages = validate(body)
        except BadRequest as error:
            return Reply(400, {"error": str(error)})

        day = self._today()
        if not self.quota.take(f"{self._quota_prefix}ip:{ip}", self.config.limits.per_ip_per_day, day):
            return Reply(429, {"error": "daily limit reached", "scope": "you"})
        if not self.quota.take(f"{self._quota_prefix}site", self.config.limits.site_per_day, day):
            return Reply(429, {"error": "daily limit reached", "scope": "site"})
        return messages

    def stream(self, messages: list[dict]):
        """One model call, streamed: yields newline-delimited JSON events.

            {"type": "text", "text": "..."}         a piece of the reply, as it is written
            {"type": "tool", "name": "search_jobs"}  the model has started calling a tool
            {"type": "done", "content": [...], "stop_reason": "..."}   the whole message
            {"type": "error", "error": "..."}       nothing more will come

        The final "done" carries the complete content blocks, thinking included, exactly as the
        API returned them, for the browser to send back unchanged on the next turn.
        """
        def line(event: dict) -> str:
            return json.dumps(event, ensure_ascii=False) + "\n"

        try:
            anthropic, client = self._connect()
        except Unavailable:
            yield line({"type": "error", "error": NOT_SET_UP, "status": 503})
            return

        try:
            with client.messages.stream(
                model=MODEL,
                max_tokens=MAX_OUTPUT_TOKENS,
                system=self.system,
                tools=self.streaming_tools,
                messages=messages,
                output_config={"effort": effort_for(messages)},
                cache_control={"type": "ephemeral"},
            ) as stream:
                for event in stream:
                    if event.type == "text":
                        yield line({"type": "text", "text": event.text})
                    elif event.type == "content_block_start" and event.content_block.type == "tool_use":
                        yield line({"type": "tool", "name": event.content_block.name})
                response = stream.get_final_message()
        except TypeError as error:
            if not _no_credentials(error):
                raise
            log.error("no credentials for the model")
            yield line({"type": "error", "error": NOT_SET_UP, "status": 503})
            return
        except ValueError:
            # a tool's input arrived as JSON the SDK could not parse at all
            log.warning("unparseable tool input in stream")
            yield line({"type": "error", "error": "the reply was garbled, try again"})
            return
        except anthropic.BadRequestError as error:
            log.warning("model rejected the request: %s", error.message)
            yield line({"type": "error", "error": "the conversation could not be continued", "status": 400})
            return
        except anthropic.RateLimitError:
            yield line({"type": "error", "error": "busy, try again shortly", "status": 503})
            return
        except anthropic.APIStatusError as error:
            log.error("model error %s: %s", error.status_code, error.message)
            yield line({"type": "error", "error": "the assistant is unavailable", "status": 502})
            return
        except anthropic.APIConnectionError:
            log.error("could not reach the model")
            yield line({"type": "error", "error": "the assistant is unavailable", "status": 502})
            return

        usage = response.usage
        log.info(
            "turn stop=%s in=%s cache_read=%s out=%s (streamed)",
            response.stop_reason, usage.input_tokens, usage.cache_read_input_tokens, usage.output_tokens,
        )
        yield line({"type": "done", "content": response.to_dict()["content"], "stop_reason": response.stop_reason})

    def _ask(self, messages: list[dict], effort: str = "low") -> Reply:
        try:
            anthropic, client = self._connect()
        except Unavailable:
            return Reply(503, {"error": NOT_SET_UP})

        try:
            response = client.messages.create(
                model=MODEL,
                max_tokens=MAX_OUTPUT_TOKENS,
                system=self.system,
                tools=self.tools,
                messages=messages,
                output_config={"effort": effort},
                cache_control={"type": "ephemeral"},  # reuse the system prompt, tools and history
            )
        except TypeError as error:
            if not _no_credentials(error):
                raise
            log.error("no credentials for the model")
            return Reply(503, {"error": NOT_SET_UP})
        except anthropic.BadRequestError as error:
            log.warning("model rejected the request: %s", error.message)
            return Reply(400, {"error": "the conversation could not be continued"})
        except anthropic.RateLimitError:
            return Reply(503, {"error": "busy, try again shortly"})
        except anthropic.APIStatusError as error:
            log.error("model error %s: %s", error.status_code, error.message)
            return Reply(502, {"error": "the assistant is unavailable"})
        except anthropic.APIConnectionError:
            log.error("could not reach the model")
            return Reply(502, {"error": "the assistant is unavailable"})

        usage = response.usage
        log.info(
            "turn stop=%s in=%s cache_read=%s out=%s",
            response.stop_reason, usage.input_tokens, usage.cache_read_input_tokens, usage.output_tokens,
        )
        return Reply(
            200,
            {
                "content": response.to_dict()["content"],
                "stop_reason": response.stop_reason,
            },
        )
