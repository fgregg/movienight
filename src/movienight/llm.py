"""Shell-out to the `claude` CLI.

We use the wrapper format that Claude Code's CLI returns and ask the model
to respond with a JSON object inside the result text. The wrapper has shape:
    {"type": "result", "subtype": "success", "result": "<text>", ...}
"""

import json
import re
import shutil
import subprocess


def _strip_fences(text):
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*\n?", "", text)
    text = re.sub(r"\n?```\s*$", "", text)
    return text.strip()


def call_json(prompt, model=None, timeout=120):
    """Send `prompt` to claude, expect the model to return a JSON object.

    Returns the parsed object. Raises if claude is not installed, the call
    fails, or the response is not valid JSON.
    """
    if shutil.which("claude") is None:
        raise RuntimeError("`claude` CLI not found on PATH")
    cmd = ["claude", "-p", prompt, "--output-format", "json"]
    if model:
        cmd.extend(["--model", model])
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"claude failed (exit {proc.returncode}):\n{proc.stderr}")
    try:
        wrapper = json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"claude wrapper not JSON: {e}\nstdout:\n{proc.stdout[:500]}")
    text = wrapper.get("result", "")
    try:
        return json.loads(_strip_fences(text))
    except json.JSONDecodeError as e:
        raise RuntimeError(f"claude response not valid JSON: {e}\nresult:\n{text[:500]}")
