"""Talks to Google's Gemini through its web API (free key from aistudio.google.com)."""
import time

import requests

from nova.config import gemini_key

BASE = "https://generativelanguage.googleapis.com/v1beta/models"
# Tried in order; the first one the key can use is remembered
MODELS = ["gemini-3.5-flash", "gemini-3.1-flash-lite", "gemini-2.5-flash"]
# Newer models "think" before answering, which is slow; keep it low. 2.5 uses a budget instead.
THINKING = {"gemini-2.5-flash": {"thinkingBudget": 0}}
DEFAULT_THINKING = {"thinkingLevel": "low"}
_working_model = None


class GeminiError(Exception):
    """A problem worth showing to the user in plain words."""


def model_name():
    return _working_model or MODELS[0]


def generate(contents, system="", tools=None, json_schema=None, temperature=0.2):
    """Sends one request and returns Gemini's reply content: {"role": "model", "parts": [...]}.

    contents:    the conversation so far, as Gemini "contents"
    tools:       function declarations the model may ask to call
    json_schema: if given, the reply is JSON in this shape
    """
    global _working_model
    key = gemini_key()
    if not key:
        raise GeminiError("Nova AI needs a free Gemini API key. Get one at aistudio.google.com, paste it "
                          "between the quotes after \"gemini_api_key\" in config.json, and restart Nova AI.")
    body = {"contents": contents, "generationConfig": {"temperature": temperature}}
    if system:
        body["system_instruction"] = {"parts": [{"text": system}]}
    if tools:
        body["tools"] = [{"functionDeclarations": tools}]
    if json_schema:
        body["generationConfig"]["responseMimeType"] = "application/json"
        body["generationConfig"]["responseSchema"] = json_schema

    # Start with the model that worked last time, but fall back to the others if it is busy
    order = [_working_model] + [m for m in MODELS if m != _working_model] if _working_model else MODELS
    busy = limited = False
    for model in order:
        with_thinking = dict(body, generationConfig=dict(
            body["generationConfig"], thinkingConfig=THINKING.get(model, DEFAULT_THINKING)))
        for attempt in range(2):  # a busy model often answers on the second try
            try:
                reply = _post(model, with_thinking, key)
                if reply.status_code == 400 and "thinking" in reply.text.lower():
                    reply = _post(model, body, key)  # this model does not accept the thinking setting
            except requests.RequestException:
                raise GeminiError("Could not reach Gemini. Check your internet connection.")
            if reply.status_code in (500, 503) and attempt == 0:
                time.sleep(2)
                continue
            break
        if reply.status_code == 404:
            continue  # this model is not available to the key; try the next one
        if reply.status_code in (500, 503):
            busy = True
            continue  # Google's servers are overloaded for this model; try the next one
        if reply.status_code == 429:
            limited = True
            continue  # the free limit is per model, so another model may still have some left
        if reply.status_code in (400, 401, 403):
            raise GeminiError(f"Gemini refused the request ({reply.status_code}). Check the API key in "
                              f"config.json. Details: {reply.text[:200]}")
        if reply.status_code != 200:
            raise GeminiError(f"Gemini answered with an error ({reply.status_code}): {reply.text[:200]}")
        _working_model = model
        candidates = reply.json().get("candidates") or []
        if not candidates or "content" not in candidates[0]:
            raise GeminiError("Gemini sent back an empty answer. Try asking again in different words.")
        content = candidates[0]["content"]
        content.setdefault("role", "model")
        content.setdefault("parts", [])
        return content
    if busy:
        raise GeminiError("Google's Gemini servers are very busy right now (error 503). This is on Google's "
                          "side and usually passes within a few minutes. Try again shortly.")
    if limited:
        raise GeminiError("You have reached Gemini's free limit for now. Wait a minute "
                          "(or until tomorrow for the daily limit) and try again.")
    raise GeminiError("None of the Gemini models in nova/gemini.py are available to your key. "
                      "Check the current model names at ai.google.dev/gemini-api/docs/models.")


def _post(model, body, key):
    return requests.post(f"{BASE}/{model}:generateContent", headers={"x-goog-api-key": key},
                         json=body, timeout=(10, 90))


def text_of(content):
    """The plain text parts of a reply (skipping hidden thought parts)."""
    return "".join(p.get("text", "") for p in content.get("parts", []) if not p.get("thought"))
