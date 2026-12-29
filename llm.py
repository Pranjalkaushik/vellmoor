"""LLM connectors on LangChain: Claude, Gemini, any OpenAI-compatible server (OpenAI, OpenRouter, Ollama, LM Studio ...)
and Claude Code (`claude -p`, wrapped as a LangChain chat model).
structured() gives the model the conversation memory as LangChain messages plus a Pydantic output schema, and returns a
validated dict - so the game parses fields, never free text. References to places, characters and objects are always
shorthand codes: [SD] place, (SAB) character, {PH} object."""
import subprocess
import tempfile
from typing import Any, Optional

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
from pydantic import BaseModel, Field

PRESETS = {
    "claudecode": {"label": "Claude Code (uses your `claude` login, no API key)", "model": "sonnet", "env": ""},
    "claude": {"label": "Claude (Anthropic)", "model": "claude-sonnet-5-5", "env": "ANTHROPIC_API_KEY"},
    "gemini": {"label": "Gemini (Google)", "model": "gemini-3.5-flash-lite", "env": "GEMINI_API_KEY"},
    "openai": {"label": "OpenAI", "base_url": "https://api.openai.com/v1", "model": "", "env": "OPENAI_API_KEY"},
    "openrouter": {"label": "OpenRouter", "base_url": "https://openrouter.ai/api/v1", "model": "", "env": "OPENROUTER_API_KEY"},
    "ollama": {"label": "Ollama (local)", "base_url": "http://localhost:11434/v1", "model": "llama3.1", "env": ""},
    "lmstudio": {"label": "LM Studio (local)", "base_url": "http://localhost:1234/v1", "model": "local-model", "env": ""},
    "custom": {"label": "Other OpenAI-compatible URL", "base_url": "", "model": "", "env": ""},
}
TOOL_CALLING = {"claude", "gemini", "openai"}  # native structured output; the rest get format instructions + a parser


class LLMError(Exception):
    pass


# ---------- output schemas ----------
class Refs(BaseModel):
    characters: list[str] = Field(default_factory=list, description="shorthand codes (no brackets) of every character your text mentions")
    places: list[str] = Field(default_factory=list, description="shorthand codes (no brackets) of every place your text mentions")
    objects: list[str] = Field(default_factory=list, description="shorthand codes (no brackets) of every object your text mentions")


class ItemQty(BaseModel):
    item: str = Field(description="object shorthand code, e.g. PH")
    qty: int = 1


class Quest(BaseModel):
    title: str
    ask: str = Field(description="what you ask, one sentence")
    needs: list[str] = Field(description="each one of: 'give <object code> to <character code>' | 'bring <object code>' | "
                                         "'kill <character code>' | 'visit <place code>' | 'talk <character code>'")
    rewards: list[str] = Field(default_factory=list, description="'<n> gold' (modest, at most 100) and/or object codes you own")


class Order(BaseModel):
    who: str = Field(description="character code of the person you order")
    to: str = Field(description="place code (send) or character code (fetch)")


class Trade(BaseModel):
    npc_gives: list[ItemQty] = Field(description="objects from YOUR inventory you hand over (GC = gold coins)")
    player_gives: list[ItemQty] = Field(description="objects from the PLAYER's inventory you take in exchange (GC = gold coins)")


class NpcReply(BaseModel):
    narration: str = Field("", description="third-person line for the narrator; only for events, else empty")
    speech: str = Field(description="1-4 sentences of in-character speech, brief actions in *asterisks*; put the shorthand "
                                    "token right after every name: (SAB) characters, [SD] places, {PH} objects")
    refs: Refs = Field(default_factory=Refs)
    attitude: int = Field(0, ge=-10, le=10, description="how this exchange changed your feelings toward the player")
    remember: str = Field("", description="one short first-person sentence you will remember about this exchange")
    give: list[ItemQty] = Field(default_factory=list, description="objects from YOUR inventory you hand the player now (gifts, paid wares, change in GC)")
    trade: Optional[Trade] = Field(None, description="a barter you agree to now: both sides' objects; compare their gold values")
    take: Optional[str] = Field(None, description="object code you pick up from the ground here")
    go: Optional[str] = Field(None, description="place code you agree to go to now")
    follow: bool = Field(False, description="you agree to travel with the player")
    stay: bool = Field(False, description="you stop following or travelling")
    quest: Optional[Quest] = Field(None, description="REQUIRED whenever you ask the player to do a task for you")
    send: Optional[Order] = Field(None, description="you order someone present to go to a place")
    fetch: Optional[Order] = Field(None, description="you send someone present to bring another character here")
    ask: Optional[str] = Field(None, description="character code of someone present your speech is addressed to and who must answer")
    attack: bool = Field(False, description="you now attack the player")
    block: bool = Field(False, description="guards and soldiers only: you stop the player leaving this place")
    unblock: bool = Field(False, description="you stop blocking the player and let them go")
    refuse: bool = Field(False, description="you refuse because the persuasion result said no")


class Narration(BaseModel):
    text: str = Field(description="2-3 vivid sentences; shorthand token right after every name: (SAB) [SD] {PH}")
    refs: Refs = Field(default_factory=Refs)


class Line(BaseModel):
    speaker: str = Field(description="character code of who speaks")
    words: str = Field(description="what they say, brief actions in *asterisks*, tokens after names")


class Overheard(BaseModel):
    lines: list[Line] = Field(description="3-6 short alternating lines")
    summary: str = Field(description="one sentence of what was said")
    refs: Refs = Field(default_factory=Refs)


class QuestCheck(BaseModel):
    quest: Optional[Quest] = Field(None, description="the task the character asked for, or null if none")


class ScenarioSpec(BaseModel):
    title: str
    start: str = Field(description="place code where the player starts")
    background: str = Field(description="2-3 sentences, second person")
    mission: str = Field(description="1-2 sentences")
    player_memories: dict[str, list[str]] = Field(default_factory=dict, description="character code -> first-person memories")


SCHEMAS = {"npc_reply": NpcReply, "narration": Narration, "overheard": Overheard, "quest_check": QuestCheck, "scenario": ScenarioSpec}


# ---------- Claude Code as a LangChain chat model ----------
class ClaudeCodeChat(BaseChatModel):
    """Headless `claude -p`: no tools, no session saved, --safe-mode skips the user's hooks/CLAUDE.md/plugins."""
    model: str = "sonnet"
    owner: Any = None  # the LLM wrapper, so Esc can kill the running process

    @property
    def _llm_type(self):
        return "claude-code"

    def _generate(self, messages, stop=None, run_manager=None, **kw):
        system = "\n\n".join(m.content for m in messages if isinstance(m, SystemMessage))
        rest = [m for m in messages if not isinstance(m, SystemMessage)]
        convo = "\n\n".join(f"{'PLAYER' if isinstance(m, HumanMessage) else 'YOU'}: {m.content}" for m in rest[:-1])
        prompt = (f"Conversation so far:\n{convo}\n\n" if convo else "") + (rest[-1].content if rest else "")
        cmd = ["claude", "-p", "--tools", "", "--safe-mode", "--no-session-persistence", "--output-format", "text",
               "--effort", "low", "--model", self.model, "--system-prompt", system]
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=tempfile.gettempdir())
            if self.owner:
                self.owner.proc = proc
            out, err = proc.communicate(prompt, timeout=180)
        except FileNotFoundError as e:
            raise LLMError("`claude` command not found - install Claude Code or pick another provider") from e
        except subprocess.TimeoutExpired as e:
            proc.kill()
            raise LLMError("claude -p timed out") from e
        finally:
            if self.owner:
                self.owner.proc = None
        if proc.returncode:
            raise LLMError("cancelled" if proc.returncode < 0 else f"claude -p failed: {(err or out).strip()[:300]}")
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=out.strip()))])


class LLM:
    def __init__(self, provider, model, api_key="", base_url=""):
        self.provider, self.model, self.api_key, self.base_url = provider, model, api_key, base_url.rstrip("/")
        self.proc = None

    def __str__(self):
        return f"{PRESETS.get(self.provider, {}).get('label', self.provider)} / {self.model}"

    def _model(self, max_tokens, fast=False):
        p = self.provider
        if p == "claudecode":
            return ClaudeCodeChat(model="haiku" if fast else self.model, owner=self)
        if p == "claude":
            from langchain_anthropic import ChatAnthropic
            return ChatAnthropic(model=self.model, api_key=self.api_key, max_tokens=max_tokens, timeout=90)
        if p == "gemini":
            from langchain_google_genai import ChatGoogleGenerativeAI
            return ChatGoogleGenerativeAI(model=self.model, google_api_key=self.api_key, max_output_tokens=max_tokens)
        from langchain_openai import ChatOpenAI
        return ChatOpenAI(model=self.model, api_key=self.api_key or "none", base_url=self.base_url or None, max_tokens=max_tokens, timeout=90)

    @staticmethod
    def _history(messages):
        return [HumanMessage(m["content"]) if m["role"] == "user" else AIMessage(m["content"]) for m in messages]

    def chat(self, system, messages, max_tokens=500, fast=False):
        """Free text (ASCII art, connection test). messages: [{"role": "user"|"assistant", "content": str}]."""
        try:
            r = self._model(max_tokens, fast).invoke([SystemMessage(system)] + self._history(messages))
        except LLMError:
            raise
        except Exception as e:
            raise LLMError(str(e)[:300]) from e
        c = r.content
        return c if isinstance(c, str) else "".join(b.get("text", "") for b in c if isinstance(b, dict))

    def structured(self, system, messages, schema, max_tokens=700, fast=False):
        """The conversation memory (earlier messages) + the last message -> a dict validated against SCHEMAS[schema].
        A reply that doesn't fit the schema is sent back once with the error so the model can fix it."""
        cls = SCHEMAS[schema]
        prompt = ChatPromptTemplate.from_messages([("system", "{system}"), MessagesPlaceholder("memory"), ("human", "{input}")])
        args = {"system": system, "memory": self._history(messages[:-1]), "input": messages[-1]["content"] if messages else "Continue."}
        model = self._model(max_tokens, fast)
        try:
            if self.provider in TOOL_CALLING:
                return (prompt | model.with_structured_output(cls)).invoke(args).model_dump()
            parser = PydanticOutputParser(pydantic_object=cls)
            args["system"] = f"{system}\n\n{parser.get_format_instructions()}\nReply with the JSON object only."
            raw = (prompt | model).invoke(args)
            try:
                return parser.parse(raw.content).model_dump()
            except Exception as e:  # one repair round: show the model its own reply and the validation error
                args["memory"] += [HumanMessage(args["input"]), AIMessage(raw.content)]
                args["input"] = f"That reply did not match the schema ({str(e)[:400]}). Reply again with only the corrected JSON object."
                return parser.parse((prompt | model).invoke(args).content).model_dump()
        except LLMError:
            raise
        except Exception as e:
            raise LLMError(str(e)[:300]) from e

    def cancel(self):
        """Kill a running `claude -p` (Esc in the UI). HTTP calls can't be interrupted; they end at their timeout."""
        if self.proc:
            self.proc.kill()
