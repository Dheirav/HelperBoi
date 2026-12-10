"""
ReAct Agent Loop Module for HelperBoi
Executes multi-step reasoning and tool-chaining (Thought -> Action -> Action Input -> Observation)
"""

import json
import logging
import re
from modules.llm_client import call_ollama
from modules.model_router import get_llm_model, select_best_model_for_task

logger = logging.getLogger("helperboi.agent_loop")


def describe_tools(registry):
    """One line per tool, with the argument names and types, so the model can write the JSON the broker needs."""
    lines = []
    for name in registry.names():
        tool = registry.get(name)
        props = tool.schema.get("properties", {})
        args = ", ".join(f'"{k}": {v.get("type", "any")}' for k, v in props.items())
        lines.append(f"- {name} {{{args}}}: {tool.description}")
    return "\n".join(lines)


def _parse_input(tool, raw):
    """Turn the model's Action Input into the argument object the broker validates.

    A JSON object is taken as it is (the first one, so trailing text the model adds is ignored). A bare
    string is accepted only for a tool with exactly one string argument, because then there is no doubt
    what it means. There is no other form: the old `path|content` split guessed, and a guess that decides
    what gets written is the thing the broker exists to remove. Returns (args, error)."""
    props = tool.schema.get("properties", {})
    raw = raw.strip()
    if raw.startswith("{"):
        try:
            obj, _ = json.JSONDecoder().raw_decode(raw)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            return obj, None
        return None, f"Action Input for {tool.name} was not valid JSON."
    if not props:
        return {}, None
    only = next(iter(props))
    if len(props) == 1 and props[only].get("type") == "string":
        return {only: raw.strip("'\"")}, None
    keys = ", ".join(props)
    return None, f"Action Input for {tool.name} must be a JSON object with the keys: {keys}."


def call_tool(broker, action, action_input):
    """Run one model-chosen action through the broker and return the text the model is shown.

    Everything the model can reach is a registered tool. An unknown name is a refusal and a log row, never
    a guess: the old loop read any existing path it was handed and built a new skill for any name."""
    name = str(action).strip().strip("'\". ").lower()
    raw = "" if action_input is None else str(action_input)
    if name in broker.registry.names():
        args, error = _parse_input(broker.registry.get(name), raw)
        if error:
            return error
    else:
        args = {}
    return broker.call(name, args).text      # an unknown name's refusal already lists the tools there are


def run_agent_loop(user_goal, max_iterations=5, model_id=None, vault_path=None, broker=None):
    """
    Execute a multi-step ReAct loop to achieve a complex goal.
    Returns: Final answer string.
    """
    import sys
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')

    if broker is None and max_iterations > 0:
        from modules.toolsession import get_broker
        broker = get_broker(vault_path)
    tools_desc = describe_tools(broker.registry) if broker else ""

    model_info = get_llm_model(model_id or select_best_model_for_task("refactor", user_goal))

    history = []
    print(f"\n[AGENT] [HelperBoi ReAct Loop Started]: \"{user_goal}\"")

    for i in range(1, max_iterations + 1):
        history_str = "\n".join(history)
        prompt = (
            "You are HelperBoi, an autonomous AI assistant.\n"
            "Achieve the user's goal by executing tools step-by-step using the ReAct (Reasoning + Acting) format.\n\n"
            "Available Tools:\n"
            f"{tools_desc}\n\n"
            "Format your response EXACTLY as:\n"
            "Thought: <your step-by-step reasoning>\n"
            "Action: <tool_name (or 'Final Answer' when finished)>\n"
            "Action Input: <a JSON object with the tool's argument names, or for a tool with one text argument just that text; "
            "or the final response to the user>\n\n"
            f"Goal: {user_goal}\n"
            f"Previous Steps:\n{history_str}\n\n"
            f"Step {i} Response:"
        )

        try:
            resp = call_ollama(prompt, endpoint=model_info["endpoint"], model=model_info["model"], timeout=45)
            if resp.startswith("(LLM error"):
                logger.warning(f"Ollama call failed during agent loop step {i}: {resp}")
                return f"Agent loop halted: {resp}"

            print(f"\n--- [Step {i}] ---")
            print(resp.strip())

            # Parse Thought, Action, Action Input
            action_match = re.search(r"Action:\s*(.+)", resp, re.I)
            input_match = re.search(r"Action Input:\s*(.+)", resp, re.I | re.S)

            action = action_match.group(1).strip() if action_match else "Final Answer"
            action_input = input_match.group(1).strip() if input_match else resp.strip()

            # Only the parsed Action ends the loop. The prompt says "Action: Final Answer"
            # when finished, so the phrase in a Thought or an Action Input is not a stop.
            if action.strip("'\". ").lower() == "final answer":
                print(f"\n[OK] [Goal Achieved]: {action_input}")
                return action_input

            # Execute tool and capture observation
            observation = call_tool(broker, action, action_input)
            obs_str = f"Observation ({action}): {observation[:1000]}"
            print(f"[OBS] {obs_str}")

            history.append(f"Thought: Executing step {i}\nAction: {action}\nAction Input: {action_input}\n{obs_str}")

        except Exception as e:
            logger.error(f"Error in agent loop iteration {i}: {e}")
            return f"Agent loop encountered error: {e}"

    print("\n[WARN] [Reached Max Iterations limit]")
    return history[-1] if history else "Completed max iterations."
