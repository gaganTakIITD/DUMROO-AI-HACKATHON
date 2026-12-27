"""The local model that turns a question into a proposed query (through Ollama).

It is sent the question, fixed instructions and the reply's JSON schema. No patient rows or
counts are sent. It runs on this machine unless OLLAMA_HOST says otherwise.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

DEFAULT_MODEL = "qwen3:4b-instruct-2507-q4_K_M"
DEFAULT_HOST = "http://127.0.0.1:11434"


SCHEMA = {
    "type": "object",
    "properties": {
        "diagnoses": {"type": "array", "items": {"type": "string"}},
        "drugs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "min_age_at_first": {"type": "integer"},
                },
                "required": ["name", "min_age_at_first"],
            },
        },
        "labs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "test": {"type": "string"},
                    "op": {"type": "string", "enum": [">", ">=", "<", "<="]},
                    "value": {"type": "number"},
                    "after_drug": {"type": "string"},
                },
                "required": ["test", "op", "value", "after_drug"],
            },
        },
        "cannot_express": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["diagnoses", "drugs", "labs", "cannot_express"],
}


SYSTEM = """You turn one question about counting patients into JSON. Copy names as the \
question says them. Never add anything the question does not say.
- diagnoses: diseases the patients have.
- drugs: medicines the patients take. min_age_at_first: the youngest age allowed when they \
started it, else 0.
- labs: test results. op is > for above/over/higher than, >= for at least, < for below/under, \
<= for at most. after_drug: the medicine the result must come after, else "".
- cannot_express: any condition that does not fit the fields above, such as sex, race, \
"not", "without", "or", averages, dates or time windows.

Question: How many people with asthma started aspirin at 40 or older?
{"diagnoses":["asthma"],"drugs":[{"name":"aspirin","min_age_at_first":40}],"labs":[],\
"cannot_express":[]}
Question: Count patients on warfarin whose potassium was at least 5 after they began it
{"diagnoses":[],"drugs":[{"name":"warfarin","min_age_at_first":0}],"labs":[{"test":\
"potassium","op":">=","value":5,"after_drug":"warfarin"}],"cannot_express":[]}
Question: How many men with anemia do not smoke?
{"diagnoses":["anemia"],"drugs":[],"labs":[],"cannot_express":["men","do not smoke"]}"""


class ModelUnavailable(Exception):
    """Ollama is not running, or the model is not installed."""


class BadReply(Exception):
    """The model answered with something that is not the JSON asked for."""


def ask_ollama(question: str) -> dict:
    """Send the question to the local model and return its JSON."""
    host = os.environ.get("OLLAMA_HOST", DEFAULT_HOST)
    host = host if "://" in host else f"http://{host}"
    name = os.environ.get("MINICDP_MODEL", DEFAULT_MODEL)
    body = {
        "model": name,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"Question: {question}"},
        ],
        "format": SCHEMA,
        "stream": False,
        "think": False,
        "keep_alive": "30m",
        "options": {"temperature": 0, "num_predict": 400},
    }
    request = urllib.request.Request(
        f"{host}/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    # No proxy: the model is local and the question should not leave the machine.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=180) as response:
            reply = json.load(response)
        return json.loads(reply["message"]["content"])
    except urllib.error.HTTPError as error:
        raise ModelUnavailable(
            f"Ollama could not run '{name}' (HTTP {error.code}). Try: ollama pull {name}"
        ) from error
    except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
        if isinstance(getattr(error, "reason", error), TimeoutError):
            raise ModelUnavailable(
                "The model took more than 3 minutes. Close other work using it and try again."
            ) from error
        raise ModelUnavailable(
            f"Ollama is not reachable at {host}. Install it from https://ollama.com/download, "
            f"then run: ollama pull {name}"
        ) from error
    except (json.JSONDecodeError, KeyError) as error:
        raise BadReply("The model did not return a usable answer; try rewording.") from error
