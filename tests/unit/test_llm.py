"""LLM providers: the shared interface, the factory and each provider's
request and response handling, with fake clients (no network)."""
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from fakes import make_fake_llm
from stores.llm.LLMEnums import LLMProviderEnums as P, StructuredOutput as S
from stores.llm.LLMInterface import (LLMError, LLMResponse, Message, closed_schema,
                                     normalize_finish, parse_json, strip_thinking)
from stores.llm.LLMProviderFactory import DEFAULT_MODELS, UNSUPPORTED, LLMProviderFactory
from utils.config import Settings

OK_SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}


class Person(BaseModel):
    name: str
    age: int


# ------------------------- helpers -------------------------

def test_strip_thinking():
    assert strip_thinking("<think>\nhmm\n</think>\nHello") == "Hello"
    assert strip_thinking("<Reasoning>x</Reasoning> a <thinking>y</thinking>b") == "a b"
    assert strip_thinking(None) == ""


@pytest.mark.parametrize("text, value", [
    ('{"a": 1}', {"a": 1}),
    ('```json\n{"a": 1}\n```', {"a": 1}),
    ('Sure! Here it is: {"a": [1, 2]} hope that helps', {"a": [1, 2]}),
    ("<think>{not json}</think>[1, 2]", [1, 2]),
    ('noise {broken then {"b": true}', {"b": True}),
])
def test_parse_json(text, value):
    assert parse_json(text) == value


def test_parse_json_without_json():
    with pytest.raises(ValueError):
        parse_json("no json here")


def test_closed_schema_does_not_change_the_input():
    schema = {"type": "object", "properties": {
        "items": {"type": "array", "items": {"type": "object", "properties": {"x": {}}}},
        "extra": {"type": "object", "additionalProperties": True}}}
    closed = closed_schema(schema)
    assert closed["additionalProperties"] is False
    assert closed["properties"]["items"]["items"]["additionalProperties"] is False
    assert closed["properties"]["extra"]["additionalProperties"] is True
    assert "additionalProperties" not in schema


def test_normalize_finish():
    assert normalize_finish(None) is None
    assert normalize_finish("end_turn", {"end_turn": "stop"}) == "stop"
    assert normalize_finish("STOP") == "stop"
    assert normalize_finish(SimpleNamespace(name="MAX_TOKENS"), {"MAX_TOKENS": "length"}) == "length"


# ------------------------- interface -------------------------

def test_generate():
    llm = make_fake_llm(["<think>plan</think>Hello"], temperature=0.3, max_tokens=100)
    response = llm.generate("Hi", system="Be brief.")
    assert response.text == "Hello" and response.model == "fake-llm"
    request = llm.requests[0]
    assert request.messages == [Message("user", "Hi")] and request.system == "Be brief."
    assert request.max_tokens == 100 and request.temperature == 0.3
    assert request.json_schema is None and request.json_mode is None
    # Per-call values win.
    llm.generate("Hi", max_tokens=5, temperature=0)
    assert llm.requests[1].max_tokens == 5 and llm.requests[1].temperature == 0


def test_generate_with_messages():
    llm = make_fake_llm()
    llm.generate([{"role": "system", "content": "Rules."}, {"role": "user", "content": "a"},
                  Message("assistant", "b"), {"role": "user", "content": "c"}],
                 system="Base.")
    request = llm.requests[0]
    assert request.system == "Base.\n\nRules."
    assert [m.role for m in request.messages] == ["user", "assistant", "user"]


@pytest.mark.parametrize("prompt", [
    "", "   ", [], [{"role": "assistant", "content": "x"}],
    [{"role": "tool", "content": "x"}], [{"role": "user", "content": ""}], 42,
])
def test_generate_rejects_bad_prompts(prompt):
    llm = make_fake_llm()
    with pytest.raises(ValueError):
        llm.generate(prompt)
    assert llm.requests == []


@pytest.mark.parametrize("kwargs", [{"max_tokens": 0}, {"temperature": 3}])
def test_generate_rejects_bad_options(kwargs):
    with pytest.raises(ValueError):
        make_fake_llm().generate("hi", **kwargs)


@pytest.mark.parametrize("kwargs", [
    {"model_name": ""}, {"temperature": -1}, {"max_tokens": 0},
    {"structured_output": "xml"},
])
def test_init_validation(kwargs):
    with pytest.raises(ValueError):
        make_fake_llm(**kwargs)


def test_failures_are_wrapped():
    llm = make_fake_llm([ConnectionError("refused")])
    with pytest.raises(LLMError, match="OPENAI_COMPATIBLE model 'fake-llm' failed: refused"):
        llm.generate("hi")


def test_empty_reply():
    cut = LLMResponse(text="<think>long</think>", model="m", finish_reason="length")
    with pytest.raises(LLMError, match="raise LLM_MAX_TOKENS"):
        make_fake_llm([cut]).generate("hi")
    blocked = LLMResponse(text="", model="m", finish_reason="content_filter")
    with pytest.raises(LLMError, match="content filter"):
        make_fake_llm([blocked]).generate("hi")


def test_generate_json_schema_mode():
    llm = make_fake_llm(['{"ok": true}'])
    response = llm.generate_json("check", OK_SCHEMA, system="Sys.")
    assert response.data == {"ok": True} and response.attempts == 1
    request = llm.requests[0]
    assert request.json_mode == S.SCHEMA and request.json_schema == OK_SCHEMA
    assert request.system == "Sys.\n\nReply with JSON only."


def test_generate_json_json_and_prompt_modes_put_the_schema_in_the_prompt():
    llm = make_fake_llm(['{"ok": false}'], structured_output="json")
    llm.generate_json("check", OK_SCHEMA)
    assert llm.requests[0].json_mode == S.JSON and '"required": ["ok"]' in llm.requests[0].system

    llm = make_fake_llm(['{"ok": false}'], structured_output=" PROMPT ")
    assert llm.structured_output == S.PROMPT
    llm.generate_json("check", OK_SCHEMA)
    assert llm.requests[0].json_mode is None and "JSON schema" in llm.requests[0].system


def test_generate_json_pydantic_model():
    llm = make_fake_llm(['```json\n{"name": "Ada", "age": 36}\n```'])
    response = llm.generate_json("who", Person)
    assert response.data == Person(name="Ada", age=36)
    assert llm.requests[0].json_schema["properties"]["age"]["type"] == "integer"


def test_generate_json_retries_once_with_the_error():
    llm = make_fake_llm(['{"name": "Ada"}', '{"name": "Ada", "age": 36}'])
    response = llm.generate_json("who", Person)
    assert response.data.age == 36 and response.attempts == 2
    assert response.input_tokens == 20 and response.output_tokens == 10
    retry = llm.requests[1].messages
    assert [m.role for m in retry] == ["user", "assistant", "user"]
    assert retry[1].content == '{"name": "Ada"}' and "age" in retry[2].content


def test_generate_json_gives_up():
    llm = make_fake_llm(["not json"])
    with pytest.raises(LLMError, match="did not return valid JSON after 2 attempt"):
        llm.generate_json("x", OK_SCHEMA)
    assert len(llm.requests) == 2

    llm = make_fake_llm(["[1]"], json_retries=0)
    with pytest.raises(LLMError, match="not a JSON object"):
        llm.generate_json("x", OK_SCHEMA)
    assert len(llm.requests) == 1


def test_generate_json_reports_a_cut_reply():
    cut = LLMResponse(text='{"ok": tr', model="m", finish_reason="length")
    with pytest.raises(LLMError, match="cut at max_tokens=4096"):
        make_fake_llm([cut], json_retries=0).generate_json("x", OK_SCHEMA)


def test_generate_json_failure_hints_at_the_mode():
    with pytest.raises(LLMError, match="LLM_STRUCTURED_OUTPUT=json or prompt"):
        make_fake_llm([RuntimeError("response_format unsupported")]).generate_json("x", OK_SCHEMA)


class _StatusError(Exception):
    def __init__(self, status_code):
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


class APIConnectionError(Exception):
    pass


@pytest.mark.parametrize("error", [
    ConnectionError("Connection refused"), TimeoutError("timed out"),
    APIConnectionError("Connection error."), _StatusError(401), _StatusError(429),
])
def test_generate_json_no_mode_hint_when_the_server_was_not_reached(error):
    with pytest.raises(LLMError) as info:
        make_fake_llm([error]).generate_json("x", OK_SCHEMA)
    assert "LLM_STRUCTURED_OUTPUT" not in str(info.value)


def test_generate_json_mode_hint_on_a_bad_request():
    with pytest.raises(LLMError, match="LLM_STRUCTURED_OUTPUT=json or prompt"):
        make_fake_llm([_StatusError(400)]).generate_json("x", OK_SCHEMA)


@pytest.mark.parametrize("schema", [{}, "object", str])
def test_generate_json_rejects_bad_schemas(schema):
    with pytest.raises(ValueError):
        make_fake_llm().generate_json("x", schema)


def test_info():
    assert make_fake_llm(temperature=0.2).info() == {
        "provider": "OPENAI_COMPATIBLE", "model": "fake-llm", "max_tokens": 4096,
        "temperature": 0.2, "structured_output": "schema"}


# ------------------------- factory -------------------------

def settings(**values):
    return Settings.model_construct(**values)


def create(provider, **values):
    return LLMProviderFactory(settings(**values)).create(provider)


HOSTED_COMPATIBLE = [P.OPENROUTER, P.GROQ, P.XAI, P.TOGETHER, P.FIREWORKS, P.CEREBRAS,
                     P.DEEPINFRA]


@pytest.mark.parametrize("provider", sorted(set(P) - set(UNSUPPORTED), key=lambda p: p.value))
def test_factory_creates_every_provider(provider):
    values = {"LLM_MODEL": "some-model", "LLM_API_KEY": "key"}
    if provider == P.AZURE_OPENAI:
        values["LLM_URL"] = "https://example.openai.azure.com"
    if provider == P.OPENAI_COMPATIBLE:
        values["LLM_URL"] = "http://localhost:9000/v1"
    if provider == P.BEDROCK:
        values.pop("LLM_API_KEY")
    llm = create(provider.value.lower(), **values)
    assert llm.PROVIDER == provider and llm.model_name == "some-model"
    assert llm.max_tokens == 4096 and llm.temperature is None
    assert llm.structured_output in llm.STRUCTURED_MODES


@pytest.mark.parametrize("provider, model", sorted(DEFAULT_MODELS.items(), key=lambda i: i[0].value))
def test_factory_default_models(provider, model):
    values = {} if provider == P.BEDROCK else {"LLM_API_KEY": "key"}
    assert create(provider.value, **values).model_name == model


@pytest.mark.parametrize("provider", [P.VLLM, P.OPENROUTER, P.AZURE_OPENAI])
def test_factory_needs_a_model(provider):
    with pytest.raises(ValueError, match="LLM_MODEL"):
        create(provider.value, LLM_API_KEY="k", LLM_URL="https://x.openai.azure.com")


def test_factory_needs_a_model_for_a_custom_openai_url():
    with pytest.raises(ValueError, match="Set LLM_MODEL"):
        create("OPENAI", LLM_URL="http://localhost:1/v1")


@pytest.mark.parametrize("provider", sorted(UNSUPPORTED, key=lambda p: p.value))
def test_factory_unsupported(provider):
    with pytest.raises(ValueError, match="OLLAMA"):
        create(provider.value)


def test_factory_unknown():
    with pytest.raises(ValueError, match="Unknown LLM provider"):
        create("nope")


@pytest.mark.parametrize("provider", HOSTED_COMPATIBLE)
def test_hosted_compatible_needs_a_key(provider):
    with pytest.raises(ValueError, match="LLM_API_KEY"):
        create(provider.value, LLM_MODEL="m")


def test_self_hosted_urls():
    assert create("VLLM", LLM_MODEL="m").base_url == "http://localhost:8000/v1"
    assert create("LMSTUDIO", LLM_MODEL="m").base_url == "http://localhost:1234/v1"
    assert create("VLLM", LLM_MODEL="m", LLM_URL="http://gpu:8000/v1").base_url == \
        "http://gpu:8000/v1"
    with pytest.raises(ValueError, match="LLM_URL"):
        create("OPENAI_COMPATIBLE", LLM_MODEL="m")
    with pytest.raises(ValueError, match="LLM_URL"):
        create("AZURE_OPENAI", LLM_MODEL="deployment")


def test_nvidia_key_only_for_the_hosted_api():
    with pytest.raises(ValueError, match="LLM_API_KEY"):
        create("NVIDIA", LLM_MODEL="m")
    assert create("NVIDIA", LLM_MODEL="m", LLM_URL="http://nim:8000/v1").api_key is None


def test_factory_settings_reach_the_provider():
    llm = create("OPENAI", LLM_API_KEY="k", LLM_TEMPERATURE=0.1, LLM_MAX_TOKENS=256,
                 LLM_STRUCTURED_OUTPUT="json", LLM_TIMEOUT=5.0, LLM_MAX_RETRIES=0)
    assert (llm.temperature, llm.max_tokens, llm.structured_output) == (0.1, 256, S.JSON)
    assert (llm.timeout, llm.max_retries, llm.api_key) == (5.0, 0, "k")
    azure = create("AZURE_OPENAI", LLM_MODEL="d", LLM_URL="https://x.openai.azure.com",
                   AZURE_OPENAI_API_VERSION="2025-01-01")
    assert azure.api_version == "2025-01-01"
    ollama = create("OLLAMA", LLM_URL="http://gpu:11434")
    assert ollama.host == "http://gpu:11434"
    hf = create("HUGGINGFACE", LLM_MODEL="m", LLM_API_KEY="t",
                HUGGINGFACE_INFERENCE_PROVIDER="together")
    assert (hf.token, hf.inference_provider) == ("t", "together")


@pytest.mark.parametrize("provider, mode", [
    ("DEEPSEEK", "schema"), ("ANTHROPIC", "json"), ("BEDROCK", "schema"), ("LMSTUDIO", "json"),
])
def test_factory_rejects_unsupported_structured_modes(provider, mode):
    values = {"LLM_MODEL": "m", "LLM_STRUCTURED_OUTPUT": mode}
    if provider != "BEDROCK":
        values["LLM_API_KEY"] = "k"
    with pytest.raises(ValueError, match="does not support"):
        create(provider, **values)


def test_gemini_api_key_or_vertex():
    with pytest.raises(ValueError, match="not both"):
        create("GEMINI", LLM_API_KEY="k", GOOGLE_CLOUD_PROJECT="p")
    vertex = create("GEMINI", GOOGLE_CLOUD_PROJECT="p", GOOGLE_CLOUD_LOCATION="europe-west4")
    assert (vertex.vertex_project, vertex.vertex_location) == ("p", "europe-west4")


def test_bedrock_rejects_an_api_key():
    with pytest.raises(ValueError, match="AWS_BEARER_TOKEN_BEDROCK"):
        create("BEDROCK", LLM_API_KEY="k")


# ------------------------- providers -------------------------

class Recorder:
    """Records the keyword arguments of each call and returns ``reply``."""

    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return self.reply


def chat_completion(text, finish="stop"):
    return SimpleNamespace(
        model="served-model",
        choices=[SimpleNamespace(message=SimpleNamespace(content=text), finish_reason=finish)],
        usage=SimpleNamespace(prompt_tokens=7, completion_tokens=3))


def test_openai_request_and_response():
    llm = create("OPENAI", LLM_API_KEY="k", LLM_MODEL="gpt-x", LLM_TEMPERATURE=0.5)
    create_call = Recorder(chat_completion('{"ok": true}'))
    llm.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create_call)))
    response = llm.generate_json("check", OK_SCHEMA, system="Sys.")
    call = create_call.calls[0]
    assert call["model"] == "gpt-x" and call["max_completion_tokens"] == 4096
    assert call["temperature"] == 0.5
    assert call["messages"][0] == {"role": "system", "content": "Sys.\n\nReply with JSON only."}
    assert call["messages"][1] == {"role": "user", "content": "check"}
    assert call["response_format"] == {"type": "json_schema", "json_schema": {
        "name": "response", "schema": OK_SCHEMA}}
    assert response.data == {"ok": True} and response.model == "served-model"
    assert (response.input_tokens, response.output_tokens) == (7, 3)


def test_openai_compatible_uses_max_tokens_and_json_mode():
    llm = create("GROQ", LLM_API_KEY="k", LLM_MODEL="llama")
    create_call = Recorder(chat_completion('{"ok": true}'))
    llm.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create_call)))
    llm.generate_json("check", OK_SCHEMA)
    call = create_call.calls[0]
    assert call["max_tokens"] == 4096 and "max_completion_tokens" not in call
    assert "temperature" not in call and call["response_format"] == {"type": "json_object"}


def test_openai_text_parts_and_no_choices():
    llm = create("VLLM", LLM_MODEL="m")
    parts = chat_completion([{"type": "text", "text": "a"}, {"type": "text", "text": "b"}])
    llm.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=Recorder(parts))))
    assert llm.generate("x").text == "ab"
    llm.client.chat.completions.create = Recorder(SimpleNamespace(choices=[]))
    with pytest.raises(LLMError, match="no choices"):
        llm.generate("x")


def test_anthropic_request_and_response():
    llm = create("ANTHROPIC", LLM_API_KEY="k")
    reply = SimpleNamespace(
        model="claude-haiku-5-5", stop_reason="end_turn",
        content=[SimpleNamespace(type="thinking", thinking="..."),
                 SimpleNamespace(type="text", text='{"ok": '),
                 SimpleNamespace(type="text", text="true}")],
        usage=SimpleNamespace(input_tokens=11, output_tokens=4))
    create_call = Recorder(reply)
    llm.client = SimpleNamespace(messages=SimpleNamespace(create=create_call))
    response = llm.generate_json("check", OK_SCHEMA)
    call = create_call.calls[0]
    assert call["model"] == "claude-haiku-5-5" and call["max_tokens"] == 4096
    assert call["system"] == "Reply with JSON only." and "temperature" not in call
    assert call["output_config"] == {"format": {"type": "json_schema", "schema": {
        **OK_SCHEMA, "additionalProperties": False}}}
    assert response.data == {"ok": True} and response.finish_reason == "stop"
    assert (response.input_tokens, response.output_tokens) == (11, 4)

    llm.client.messages.create = Recorder(SimpleNamespace(
        model="m", stop_reason="max_tokens", content=[], usage=None))
    with pytest.raises(LLMError, match="max_tokens"):
        llm.generate("x")


def test_gemini_request_and_response():
    from google.genai import types

    llm = create("GEMINI", LLM_API_KEY="k", LLM_TEMPERATURE=0.0)
    reply = SimpleNamespace(
        text='{"ok": true}', prompt_feedback=None,
        candidates=[SimpleNamespace(finish_reason=types.FinishReason.STOP)],
        usage_metadata=SimpleNamespace(prompt_token_count=9, candidates_token_count=2))
    generate = Recorder(reply)
    llm.client = SimpleNamespace(models=SimpleNamespace(generate_content=generate))
    response = llm.generate_json([Message("user", "a"), Message("assistant", "b"),
                                  Message("user", "c")], OK_SCHEMA)
    call = generate.calls[0]
    assert [c.role for c in call["contents"]] == ["user", "model", "user"]
    config = call["config"]
    assert config.max_output_tokens == 4096 and config.temperature == 0.0
    assert config.response_mime_type == "application/json"
    assert config.response_json_schema == OK_SCHEMA
    assert response.data == {"ok": True} and response.finish_reason == "stop"
    assert (response.input_tokens, response.output_tokens) == (9, 2)

    llm.client.models.generate_content = Recorder(SimpleNamespace(
        text=None, candidates=[], prompt_feedback=SimpleNamespace(block_reason="SAFETY"),
        usage_metadata=None))
    with pytest.raises(LLMError, match="content filter"):
        llm.generate("x")


def test_mistral_request_and_response():
    llm = create("MISTRAL", LLM_API_KEY="k")
    complete = Recorder(chat_completion("hello", finish="model_length"))
    llm.client = SimpleNamespace(chat=SimpleNamespace(complete=complete))
    response = llm.generate("x", temperature=0.2)
    call = complete.calls[0]
    assert call["model"] == "mistral-small-latest" and call["max_tokens"] == 4096
    assert call["temperature"] == 0.2 and "response_format" not in call
    assert response.text == "hello" and response.finish_reason == "length"


def test_cohere_request_and_response():
    llm = create("COHERE", LLM_API_KEY="k")
    reply = SimpleNamespace(
        finish_reason="COMPLETE",
        message=SimpleNamespace(content=[SimpleNamespace(type="thinking", text="hmm"),
                                         SimpleNamespace(type="text", text='{"ok": true}')]),
        usage=SimpleNamespace(tokens=SimpleNamespace(input_tokens=5.0, output_tokens=2.0)))
    chat = Recorder(reply)
    llm.client = SimpleNamespace(chat=chat)
    response = llm.generate_json("check", OK_SCHEMA)
    assert chat.calls[0]["response_format"] == {"type": "json_object", "json_schema": OK_SCHEMA}
    assert response.data == {"ok": True} and response.finish_reason == "stop"
    assert (response.input_tokens, response.output_tokens) == (5, 2)


def test_ollama_request_and_response():
    llm = create("OLLAMA", LLM_MAX_TOKENS=64)
    reply = SimpleNamespace(model="llama3.2", done_reason="stop", prompt_eval_count=8,
                            eval_count=3,
                            message=SimpleNamespace(content='<think>x</think>{"ok": true}'))
    chat = Recorder(reply)
    llm.client = SimpleNamespace(chat=chat)
    response = llm.generate_json("check", OK_SCHEMA)
    call = chat.calls[0]
    assert call["options"] == {"num_predict": 64} and call["format"] == OK_SCHEMA
    assert response.data == {"ok": True}
    assert (response.input_tokens, response.output_tokens) == (8, 3)

    llm = create("OLLAMA", LLM_STRUCTURED_OUTPUT="json", LLM_TEMPERATURE=0.0)
    llm.client = SimpleNamespace(chat=chat)
    llm.generate_json("check", OK_SCHEMA)
    assert chat.calls[1]["format"] == "json" and chat.calls[1]["options"]["temperature"] == 0.0


def test_bedrock_request_and_response():
    llm = create("BEDROCK", AWS_REGION="us-east-1")
    assert llm.structured_output == S.PROMPT
    reply = {"output": {"message": {"content": [{"reasoningContent": {}},
                                                {"text": '{"ok": true}'}]}},
             "stopReason": "end_turn", "usage": {"inputTokens": 6, "outputTokens": 2}}
    converse = Recorder(reply)
    llm.client = SimpleNamespace(converse=converse)
    response = llm.generate_json("check", OK_SCHEMA)
    call = converse.calls[0]
    assert call["modelId"] == "amazon.nova-lite-v1:0"
    assert call["messages"] == [{"role": "user", "content": [{"text": "check"}]}]
    assert call["inferenceConfig"] == {"maxTokens": 4096}
    assert "JSON schema" in call["system"][0]["text"]
    assert response.data == {"ok": True} and response.finish_reason == "stop"


def test_huggingface_request_and_response():
    llm = create("HUGGINGFACE", LLM_MODEL="meta-llama/Llama-3.1-8B-Instruct")
    chat = Recorder(chat_completion("hi"))
    llm.client = SimpleNamespace(chat_completion=chat)
    llm.generate("x")
    assert chat.calls[0]["model"] == "meta-llama/Llama-3.1-8B-Instruct"

    tgi = create("HUGGINGFACE", LLM_MODEL="tgi", LLM_URL="http://localhost:8080/v1",
                 LLM_STRUCTURED_OUTPUT="schema")
    tgi.client = SimpleNamespace(chat_completion=Recorder(chat_completion('{"ok": true}')))
    tgi.generate_json("x", OK_SCHEMA)
    call = tgi.client.chat_completion.calls[0]
    assert "model" not in call and call["response_format"]["type"] == "json_schema"


def test_anthropic_caches_the_system_prompt_when_asked():
    llm = create("ANTHROPIC", LLM_API_KEY="k")
    reply = SimpleNamespace(model="m", stop_reason="end_turn",
                            content=[SimpleNamespace(type="text", text="hi")],
                            usage=SimpleNamespace(input_tokens=1, output_tokens=1))
    create_call = Recorder(reply)
    llm.client = SimpleNamespace(messages=SimpleNamespace(create=create_call))
    llm.generate("x", system="Long document.", cache_system=True)
    assert create_call.calls[0]["system"] == [
        {"type": "text", "text": "Long document.", "cache_control": {"type": "ephemeral"}}]
    llm.generate("x", system="Long document.")
    assert create_call.calls[1]["system"] == "Long document."
    llm.generate("x", cache_system=True)  # nothing to cache
    assert "system" not in create_call.calls[2]


def test_cache_system_is_set_only_with_a_system_prompt():
    llm = make_fake_llm()
    llm.generate("x", system="S", cache_system=True)
    llm.generate("x", system="  ", cache_system=True)
    llm.generate("x", system="S")
    assert [r.cache_system for r in llm.requests] == [True, False, False]
