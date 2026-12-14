r"""Gemini's JSON often carries LaTeX with single backslashes (\frac instead of \\frac, \( instead of \\(): invalid JSON
(«Invalid \escape»), or worse, silently wrong, because \f \t \b \r \n are JSON escapes (\frac became a form-feed + "rac").
loads() doubles every backslash that starts a LaTeX command or a LaTeX bracket, keeps the ones already doubled and real
JSON escapes (\n before ordinary text stays a line break), then reads the JSON."""
import json
import re
from typing import Any

# LaTeX commands that begin with a letter that is also a JSON escape (n t r b f u)
_ESC_CMDS = re.compile(r"(?:neq|nu|nabla|not|ne|ni|neg|nexists|ngtr|nless|nleq|ngeq|nmid|nparallel|"
                       r"times|text|textbf|textit|tfrac|theta|tan|tanh|tau|to|top|tilde|triangle|therefore|tag|"
                       r"right|rightarrow|rho|rangle|rm|rfloor|rceil|rbrace|rbrack|"
                       r"beta|bar|begin|bot|bullet|binom|boxed|big|bigg|bmod|backslash|because|bf|"
                       r"frac|forall|flat|frown|"
                       r"underline|underbrace|uparrow|upsilon|cup|cap)(?![a-z])")
_TOKEN = re.compile(r'\\\\|\\([a-z]+)|\\(.)', re.S)


def _fix(m: "re.Match") -> str:
    whole, word, ch = m.group(0), m.group(1), m.group(2)
    if whole == "\\\\":
        return whole
    if word is not None:
        if word[0] in "ntrbfu":
            if word[0] == "u" and re.match(r"u[0-9a-f]{4}", word + "____"):
                return whole                                  # \uXXXX
            return ("\\\\" + word) if _ESC_CMDS.match(word) else whole
        return "\\\\" + word
    if ch == '"' or ch == "/":
        return whole
    return "\\\\" + ch                                        # \( \) \[ \] \{ \, \; \% … : not JSON escapes


def loads(text: str) -> Any:
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", str(text or "").strip())
    try:
        return json.loads(_TOKEN.sub(_fix, t))
    except ValueError:
        return json.loads(t)
