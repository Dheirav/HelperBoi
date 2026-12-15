"""
Agent loop for HelperBoi: native tool calling through the broker (docs/M2.md step 5).

The model is asked with Ollama's /api/chat and its `tools` list, and what it calls goes straight to the broker.
This is deliberately the same path the evaluation takes in modules/evalrun.py: the same client, the same
history shape (test_agent_loop compares the two), no system prompt, no tidying of the tool name, and the same
limits (10 steps, 120 seconds). That is
what lets the evaluation's numbers describe this loop. A change here that the evaluation does not share (a
system prompt, a retry, a name fix-up) is a change to something nobody has measured, so it comes with a run.

The old loop sent one prompt to /api/generate and read `Thought:`, `Action:` and `Action Input:` lines back with
regular expressions. That is gone, along with the code that turned a text input into arguments.
"""

import logging
import time

from modules.llm_client import LLMError
from modules.model_router import get_installed_ollama_models, get_llm_model, select_best_model_for_task
from modules.ollama_chat import OllamaChat
from modules.platform_compat import ollama_endpoint

logger = logging.getLogger("helperboi.agent_loop")

MAX_STEPS = 10
TIME_LIMIT = 120.0                 # seconds, checked between replies, as the evaluation does

# Models the evaluation has actually been run on (docs/M2.md, in order of preference). The CLI uses the first one
# that is installed, because what the numbers describe is the model that was measured. A model named by the user
# always wins, and any model must list the `tools` capability or the loop stops with the reason.
EVALUATED_MODELS = ("qwen2.5:7b",)


def choose_model(model_id=None, goal=None):
    """The model configuration the loop will use: {"model": ..., "endpoint": ...}."""
    if model_id:
        return get_llm_model(model_id)
    installed = get_installed_ollama_models() or []
    for name in EVALUATED_MODELS:
        if name in installed:
            return {"model": name, "endpoint": ollama_endpoint()}
    return get_llm_model(select_best_model_for_task("refactor", goal))


def call_tool(broker, name, args):
    """Run one model-chosen call through the broker and return the text the model is shown.

    Everything the model can reach is a registered tool. An unknown name, or arguments that are not an object,
    is a refusal and a log row, never a guess: the old loop read any existing path it was handed and built a new
    skill for any name."""
    return broker.call(name, args).text      # an unknown name's refusal already lists the tools there are


def _build_model(model_id, goal):
    info = choose_model(model_id, goal)
    client = OllamaChat(info["model"], endpoint=info["endpoint"])
    try:
        client.ensure_ready()
    except LLMError as e:
        raise LLMError(f"{e}. Models that can call tools include qwen2.5:7b (ollama pull qwen2.5:7b); "
                       "pass one with the model option.") from e
    # Loaded here, before the step loop starts its clock. A cold load has taken about a minute on the development
    # machine, and counted against the 120 seconds it made the first request of a session fail. The evaluation
    # warms the model up before its timed runs too, so this keeps the two the same.
    if not client.is_loaded():
        print("[AGENT] Loading the model. This can take a minute or two the first time.", flush=True)
        client.warm_up()
    return client


def run_agent_loop(user_goal, max_iterations=MAX_STEPS, model_id=None, vault_path=None, broker=None,
                   model=None, time_limit=TIME_LIMIT, clock=time.monotonic, conversation=None):
    """
    Let the model call tools until it answers, within a step and a time limit.
    `model` is anything with reply(history, tools), for tests; by default it is the Ollama client.
    `conversation` (modules/conversation.py) carries earlier requests and answers in front of this one, and takes this
    one when the model answers it. Without it, or on the first request of a session, the first message is the request
    alone, as in the evaluation.
    Returns: the final answer string, or a sentence saying why the loop stopped.
    """
    import sys
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')

    if max_iterations <= 0:
        return "Completed max iterations."
    if broker is None:
        from modules.toolsession import get_broker
        broker = get_broker(vault_path)
    if model is None:
        try:
            model = _build_model(model_id, user_goal)
        except LLMError as e:
            logger.warning(f"Agent loop could not start: {e}")
            return f"Agent loop halted: {e}"

    tools = broker.registry.export_schemas()
    history = (conversation.messages() if conversation is not None else []) + [{"role": "user", "content": user_goal}]
    print(f"\n[AGENT] [HelperBoi Loop Started]: \"{user_goal}\"")
    started = clock()
    last = None

    for i in range(1, max_iterations + 1):
        if clock() - started > time_limit:
            return f"Stopped: the {int(time_limit)} second limit was reached before an answer."
        try:
            reply = model.reply(history, tools)
        except LLMError as e:
            logger.warning(f"Ollama call failed during agent loop step {i}: {e}")
            return f"Agent loop halted: {e}"
        except Exception as e:
            logger.error(f"Error in agent loop iteration {i}: {e}")
            return f"Agent loop encountered error: {e}"

        extra = getattr(reply, "extra", None) or {}
        if extra.get("suspected_truncation"):
            # Ollama cuts a prompt that does not fit without saying so, so the reply may come from a conversation
            # the model only half saw. Acting on it would be acting on a guess.
            return ("Stopped: the conversation grew too long for the model's context, so it can no longer see "
                    "all of it. Ask again with a smaller request.")
        if extra.get("dropped_calls"):
            logger.warning(f"The model asked for {extra['dropped_calls'] + 1} tool calls in one reply; only the first was run.")

        print(f"\n--- [Step {i}] ---")
        if reply.tool is None:
            answer = reply.text if reply.text else "(the model gave no answer)"
            if conversation is not None and reply.text:
                conversation.remember(user_goal, reply.text)       # only what the model said, never a harness sentence
            return answer

        print(f"{reply.tool} {reply.args}")
        observation = call_tool(broker, reply.tool, reply.args)
        print(f"[OBS] ({reply.tool}): {observation[:300]}")
        last = f"{reply.tool}: {observation[:500]}"
        # Written exactly as modules/evalrun.py writes it, and not cut: each tool already limits its own output
        # (max_output_chars), and a conversation that still outgrows the context is caught by the truncation check.
        history.append({"role": "assistant", "tool_calls": [{"function": {"name": reply.tool, "arguments": reply.args}}]})
        history.append({"role": "tool", "name": reply.tool, "content": observation})

    print("\n[WARN] [Reached Max Iterations limit]")
    return f"Stopped after {max_iterations} steps without a final answer. The last result was {last}"
