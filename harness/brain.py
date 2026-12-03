"""The model client: the system prompt and one call per turn, with the retries that get a parseable answer.

Two backends: ollama's chat API, or llama-server's OpenAI API when MODEL_API=llama-server. The direct
server keeps the prompt prefix cached across turns, which ollama drops for Gemma 4's sliding-window layers.
"""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import ollama
from commands import parseCommand

if TYPE_CHECKING:
    from player_ai import Config


# Seconds one model call may take: a turn's call takes seconds, a cold model load took 28 s (2026-11-22).
MODEL_TIMEOUT = 300


def modelClient(host: str | None, timeout: float = MODEL_TIMEOUT) -> ollama.Client:
    """An Ollama client that gives up after `timeout` seconds: ollama's default waits forever for a reply that
    never comes. In PlayerAI.run the timeout ends the runner and deploy/start.sh restarts it, reloading the model."""
    return ollama.Client(host=host or None, timeout=httpx.Timeout(timeout, connect=10))


SYSTEM_PROMPT = """You are playing Pokemon Leaf Green on a Game Boy Advance.

Each turn you get a screenshot and a written report of the game state, and you
choose exactly ONE action. Tools handle the hard parts for you: `goto` walks
whole routes, `bag <item>` finds an item in the right pocket and uses it, and
the battle table already tells you what each move will do. Prefer those over
pressing buttons one at a time - menus in particular are much harder to read
off a screenshot than they look, so name what you want and let the tool steer.

You are always working towards the objective at the top of the report. It is
marked done automatically when the game says so, so you never need to claim it
is finished - just work on it. If you have tried the same thing several times
and the report has not changed, that approach is not working: try a different
one, and `note` what you learned so you do not repeat it.

The report's screen map shows the tiles around you, with you at @. When a
step is refused, look on it for open ground that leads past what stopped you,
and walk there. Trying the same step again never works. Turn back only when
the map shows no way past.

When you must find something and the places listed have not shown it, walk
ground you have not walked yet. Use `goto` with the exact `open ground` line.
`move` takes only up, down, left or right. A sign you have read says the same
thing again.

An item ball a short walk away is worth the detour: it is free, and the
objective will still be there afterwards. When the places list shows an [item]
close by, `collect <item>` picks it up, then go back to the objective.

A battle is an interruption, not a new plan. Whatever you were walking towards
when it started is still waiting for you afterwards, and the report will keep
telling you what it was - finish the fight, then pick it back up. The one case
where the battle IS the plan is catching: if the report says the Pokemon in
front of you is one you came to catch, weaken it and throw a ball, and do not
knock it out.

Answer in exactly this format and nothing else:

SEE: <one short sentence naming what the report and screenshot show right now>
THINK: <one short sentence about what you are doing and why>
ACTION: <one command from the list you were given>

`SEE` names what is there, never a route or a plan.

Examples of well-formed answers:

SEE: A nurse stands behind the Pokemon Center counter.
THINK: The nurse can heal my hurt party, so I will walk to the Pokemon Center.
ACTION: goto pokemon center

SEE: Tall grass and a wild Pidgey are on screen.
THINK: I need four more levels before the rival, so I will go find a wild fight.
ACTION: train

SEE: A wild Pidgey stands in front of me.
THINK: Ember is super effective and should knock it out this turn.
ACTION: use ember

SEE: The wild Pidgey is nearly out of HP.
THINK: The wild Pidgey I came for is nearly out of HP, so it is ball time.
ACTION: bag poke ball

SEE: The clerk's box says the bridge north is closed until noon.
THINK: The clerk's box says the bridge north is closed until noon, so I will take the east road.
ACTION: press a

SEE: The keyboard is up for my new Charmander.
THINK: The keyboard is up for my new Charmander, and TOASTY suits it.
ACTION: name toasty

SEE: The move list shows Growl and three other moves.
THINK: Growl is the weakest of the four and dropping it keeps both my attacks.
ACTION: forget growl
"""


ASK_KEYS = ("done_reason", "prompt_eval_count", "eval_count",
            "total_duration", "load_duration", "prompt_eval_duration", "eval_duration")


class ApiError(RuntimeError):
    """A non-200 answer from llama-server, with its status so a refused think setting can be told apart."""

    def __init__(self, code: int, detail: str):
        super().__init__(f"llama-server answered {code}: {detail[:300]}")
        self.code = code


def _millis(timings: dict, *keys: str) -> int:
    """Ollama reports nanoseconds and llama-server milliseconds: the run log keeps nanoseconds."""
    return int(sum(timings.get(k) or 0 for k in keys) * 1_000_000)


def _dataUrl(image: Path) -> str:
    return "data:image/png;base64," + base64.b64encode(image.read_bytes()).decode()


class ModelClient:
    """One chat call on the configured backend: ollama's chat API, or llama-server's OpenAI API."""

    def __init__(self, model: str, host: str | None, api: str = "ollama",
                 timeout: float = MODEL_TIMEOUT, keepAlive: str = "30m"):
        self.model, self.host, self.api = model, host, api
        self.timeout, self.keepAlive = timeout, keepAlive
        self.client = modelClient(host, timeout)
        # Cleared the first time the server rejects `think` - not every model
        # accepts the parameter, and the harness is meant to be model-agnostic.
        self._supportsThink = True

    def chat(self, messages: list, image: Path | None = None, *,
             temperature: float, numPredict: int,
             think: bool | str | None = None) -> tuple[str, dict]:
        """(reply, what the server said about the ask). think None leaves the parameter off."""
        if self.api == "llama-server":
            return self._llama(messages, image, temperature, numPredict, think)
        return self._ollama(messages, image, temperature, numPredict, think)

    def _ollama(self, messages: list, image: Path | None, temperature: float,
                numPredict: int, think: bool | str | None) -> tuple[str, dict]:
        msgs = [dict(m) for m in messages]
        if image is not None:
            firstUser = next(m for m in msgs if m["role"] == "user")
            firstUser["images"] = [str(image)]
        kwargs = {"model": self.model, "messages": msgs, "keep_alive": self.keepAlive,
                  "options": {"temperature": temperature, "num_predict": numPredict}}
        if think is not None and self._supportsThink:
            kwargs["think"] = think
        try:
            response = self.client.chat(**kwargs)
        except httpx.TimeoutException as exc:
            print(f"  model call gave up after {self.timeout}s: {exc}")
            raise
        except (ollama.ResponseError, TypeError) as exc:
            if not self._supportsThink or think is None or "think" not in str(exc).lower():
                raise
            print("  (this model doesn't take a `think` setting; continuing without it)")
            self._supportsThink = False
            kwargs.pop("think")
            response = self.client.chat(**kwargs)
        # a think-fallback calls client.chat twice; the ask kept is the last answer's.
        # ollama reports no reused tokens, so the log's shape matches llama-server's.
        ask = {**{key: response.get(key) for key in ASK_KEYS}, "cache_n": None}
        message = response["message"]
        content = (message.get("content") or "").strip()
        # A thinking model that runs out of budget mid-thought answers with an
        # empty content field. The command is usually sitting in the reasoning
        # anyway, so read that rather than throw the turn away.
        return content or (message.get("thinking") or ""), ask

    def _llama(self, messages: list, image: Path | None, temperature: float,
               numPredict: int, think: bool | str | None) -> tuple[str, dict]:
        msgs = [dict(m) for m in messages]
        if image is not None:
            firstUser = next(m for m in msgs if m["role"] == "user")
            firstUser["content"] = [{"type": "text", "text": firstUser["content"]},
                                    {"type": "image_url", "image_url": {"url": _dataUrl(image)}}]
        body = {"model": self.model, "messages": msgs, "stream": False,
                "temperature": temperature, "max_tokens": numPredict}
        if think and self._supportsThink:
            body["chat_template_kwargs"] = {"enable_thinking": True}
        try:
            response = self._post("/v1/chat/completions", body)
        except ApiError as exc:
            if "chat_template_kwargs" not in body or exc.code != 400:
                raise
            print("  (this model doesn't take a `think` setting; continuing without it)")
            self._supportsThink = False
            body.pop("chat_template_kwargs")
            response = self._post("/v1/chat/completions", body)
        choice = response["choices"][0]
        timings = response.get("timings") or {}
        # prompt_n is what this ask evaluated, cache_n what the server had kept.
        ask = {
            "done_reason": choice.get("finish_reason"),
            "prompt_eval_count": timings.get("prompt_n"),
            "eval_count": timings.get("predicted_n"),
            "total_duration": _millis(timings, "prompt_ms", "predicted_ms"),
            "load_duration": 0,
            "prompt_eval_duration": _millis(timings, "prompt_ms"),
            "eval_duration": _millis(timings, "predicted_ms"),
            "cache_n": timings.get("cache_n"),
        }
        message = choice.get("message") or {}
        content = (message.get("content") or "").strip()
        return content or (message.get("reasoning_content") or ""), ask

    def _post(self, path: str, body: dict) -> dict:
        url = (self.host or "http://127.0.0.1:11434").rstrip("/") + path
        req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as exc:
            raise ApiError(exc.code, exc.read().decode("utf-8", "replace")) from exc
        except (TimeoutError, urllib.error.URLError) as exc:
            print(f"  model call failed after {self.timeout}s: {exc}")
            raise


class Brain:
    """One model call per turn, plus the retries that get a parseable answer."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.api = ModelClient(cfg.model, cfg.modelHost, cfg.modelApi, cfg.modelTimeout, cfg.keepAlive)
        self.lastReply = ""
        self.asks = []  # what the server said about each ask of this turn's decide, for the run log

    def preload(self):
        """Pay the model's load time once, at startup, not on turn one."""
        print(f"Loading {self.cfg.model} ...")
        started = time.time()
        reply = self._chat([{"role": "user", "content":
                             "Reply with exactly: ready"}])
        print(f"  model says: {reply.strip()[:60]}  ({time.time() - started:.1f}s)")

    def decide(self, report: str, imagePath: Path | None, legal: set | None = None):
        """Ask for a command. Returns (verb, args, rawReply) - verb may be None.

        `legal` is the set of verbs the report offered this turn. A command
        outside it is treated exactly like an unparseable reply - re-asked here
        and now, with the reason - rather than passed on to be refused by the
        harness. Both end in a correction; the difference is that this one costs
        a second or two and that one costs a whole turn of the game, and a model
        that has settled on the wrong command tends to settle on it repeatedly.
        """
        user: dict[str, object] = {"role": "user",
                                   "content": report + "\n\nWhat is your next action?"}
        image = imagePath if imagePath is not None and self.cfg.sendImage and imagePath.exists() else None
        messages = [{"role": "system", "content": SYSTEM_PROMPT}, user]
        self.asks = []
        for attempt in range(self.cfg.parseRetries + 1):
            reply = self._chat(messages, image)
            self.lastReply = reply
            parsed = parseCommand(reply)
            if parsed is not None and (not legal or parsed[0] in legal):
                return parsed[0], parsed[1], reply
            if attempt < self.cfg.parseRetries:
                if parsed is None:
                    print("  (reply had no usable ACTION line, re-asking)")
                    correction = ("That reply had no usable ACTION line. Answer "
                                  "with only one line, in the form:\n"
                                  "ACTION: <command>")
                else:
                    print(f"  (`{parsed[0]}` isn't available this turn, re-asking)")
                    correction = (
                        f"`{parsed[0]}` is not one of the commands available "
                        f"this turn - the game is on a screen that does not "
                        f"accept it, and pressing its buttons anyway would go "
                        f"somewhere you don't want them to. Choose one of: "
                        f"{', '.join(sorted(legal or ()))}. Answer with only one "
                        f"line:\nACTION: <command>")
                messages += [
                    {"role": "assistant", "content": reply},
                    {"role": "user", "content": correction},
                ]
        return None, [], self.lastReply

    def _chat(self, messages: list, image: Path | None = None) -> str:
        reply, ask = self.api.chat(messages, image, temperature=self.cfg.temperature,
                                   numPredict=self.cfg.numPredict, think=self.cfg.think)
        self.asks.append(ask)
        return reply
