# /// script
# requires-python = ">=3.11"
# dependencies = ["jevlin>=0.2.0", "openai==3.66.0"]
# ///
"""A chat-completions tool loop with dated web search.

The model gets `search` and `read` from `jevlin.tools.ToolSet`. The cutoff is the operator's: `--as-of` sets it, and
no tool argument can move it. Keys: `JEVLIN_API_KEY` (or `JEVLIN_KEY_FILE`, a path) for Jevlin, `OPENAI_API_KEY` for
OpenAI; neither is printed or read from the command line.

    python openai_tools.py --as-of 2026-03-01T00:00:00Z --model MODEL "your question"
"""
import argparse
import os

from jevlin import Client, KeySource
from jevlin.tools import ToolSet
from openai import OpenAI


def make_client() -> Client:
    path = os.environ.get("JEVLIN_KEY_FILE")
    return Client(key=KeySource.from_file(path)) if path else Client()  # else JEVLIN_API_KEY


def answer(question: str, model: str, as_of: str, max_turns: int, llm: OpenAI | None = None) -> str:
    tools = ToolSet(make_client(), as_of=as_of)  # one per episode: it holds the episode's counters
    schemas = tools.definitions("openai")
    llm = llm or OpenAI()
    messages: list[dict[str, object]] = [{"role": "user", "content": question}]
    for _ in range(max_turns):
        reply = llm.chat.completions.create(model=model, messages=messages, tools=schemas).choices[0].message  # type: ignore[arg-type]
        messages.append(reply.model_dump(exclude_none=True))
        if not reply.tool_calls:
            return reply.content or ""
        for call in reply.tool_calls:
            if call.type == "function":
                observation = tools.call(call.function.name, call.function.arguments)
            else:  # a custom tool call: not ours
                observation = tools.call("", {})
            messages.append({"role": "tool", "tool_call_id": call.id, "content": observation})
    return "(no answer within the turn limit)"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("question")
    parser.add_argument("--model", required=True)
    parser.add_argument("--as-of", required=True, help="the cutoff, RFC 3339 with Z or an offset")
    parser.add_argument("--max-turns", type=int, default=6)
    args = parser.parse_args()
    print(answer(args.question, args.model, args.as_of, args.max_turns))


if __name__ == "__main__":
    main()
