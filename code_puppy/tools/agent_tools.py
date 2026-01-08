# agent_tools.py
import asyncio
import hashlib
import itertools
import json
import pickle
import re
import traceback
from datetime import datetime
from pathlib import Path
from typing import List, Set, Any

from dbos import DBOS, SetWorkflowID
from pydantic import BaseModel

# Import Agent from pydantic_ai to create temporary agents for invocation
from pydantic_ai import Agent, RunContext, UsageLimits
from pydantic_ai.messages import ModelMessage

from code_puppy.config import (
    DATA_DIR,
    get_message_limit,
    get_use_dbos,
    get_value,
)
from code_puppy.messaging import (
    SubAgentInvocationMessage,
    SubAgentResponseMessage,
    emit_error,
    emit_info,
    get_message_bus,
    get_session_context,
    set_session_context,
)
from code_puppy.model_factory import ModelFactory, make_model_settings
from code_puppy.tools.common import generate_group_id

# Set to track active subagent invocation tasks
_active_subagent_tasks: Set[asyncio.Task] = set()

# Atomic counter for DBOS workflow IDs - ensures uniqueness even in rapid back-to-back calls
# itertools.count() is thread-safe for next() calls
_dbos_workflow_counter = itertools.count()


def _generate_dbos_workflow_id(base_id: str) -> str:
    """Generate a unique DBOS workflow ID by appending an atomic counter.

    DBOS requires workflow IDs to be unique across all executions.
    This function ensures uniqueness by combining the base_id with
    an atomically incrementing counter.

    Args:
        base_id: The base identifier (e.g., group_id from generate_group_id)

    Returns:
        A unique workflow ID in format: {base_id}-wf-{counter}
    """
    counter = next(_dbos_workflow_counter)
    return f"{base_id}-wf-{counter}"


def _generate_session_hash_suffix() -> str:
    """Generate a short SHA1 hash suffix based on current timestamp for uniqueness.

    Returns:
        A 6-character hex string, e.g., "a3f2b1"
    """
    timestamp = str(datetime.now().timestamp())
    return hashlib.sha1(timestamp.encode()).hexdigest()[:6]


# Regex pattern for kebab-case session IDs
SESSION_ID_PATTERN = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
SESSION_ID_MAX_LENGTH = 128


def _validate_session_id(session_id: str) -> None:
    """Validate that a session ID follows kebab-case naming conventions.

    Args:
        session_id: The session identifier to validate

    Raises:
        ValueError: If the session_id is invalid

    Valid format:
        - Lowercase letters (a-z)
        - Numbers (0-9)
        - Hyphens (-) to separate words
        - No uppercase, no underscores, no special characters
        - Length between 1 and 128 characters

    Examples:
        Valid: "my-session", "agent-session-1", "discussion-about-code"
        Invalid: "MySession", "my_session", "my session", "my--session"
    """
    if not session_id:
        raise ValueError("session_id cannot be empty")

    if len(session_id) > SESSION_ID_MAX_LENGTH:
        raise ValueError(
            f"Invalid session_id '{session_id}': must be {SESSION_ID_MAX_LENGTH} characters or less"
        )

    if not SESSION_ID_PATTERN.match(session_id):
        raise ValueError(
            f"Invalid session_id '{session_id}': must be kebab-case "
            "(lowercase letters, numbers, and hyphens only). "
            "Examples: 'my-session', 'agent-session-1', 'discussion-about-code'"
        )


def _get_subagent_sessions_dir() -> Path:
    """Get the directory for storing subagent session data.

    Returns:
        Path to XDG data directory/subagent_sessions/
    """
    sessions_dir = Path(DATA_DIR) / "subagent_sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    return sessions_dir


def _save_session_history(
    session_id: str,
    message_history: List[ModelMessage],
    agent_name: str,
    initial_prompt: str | None = None,
) -> None:
    """Save session history to filesystem.

    Args:
        session_id: The session identifier (must be kebab-case)
        message_history: List of messages to save
        agent_name: Name of the agent being invoked
        initial_prompt: The first prompt that started this session (for .txt metadata)

    Raises:
        ValueError: If session_id is not valid kebab-case format
    """
    # Validate session_id format before saving
    _validate_session_id(session_id)

    sessions_dir = _get_subagent_sessions_dir()

    # Save pickle file with message history
    pkl_path = sessions_dir / f"{session_id}.pkl"
    with open(pkl_path, "wb") as f:
        pickle.dump(message_history, f)

    # Save or update txt file with metadata
    txt_path = sessions_dir / f"{session_id}.txt"
    if not txt_path.exists() and initial_prompt:
        # Only write initial metadata on first save
        metadata = {
            "session_id": session_id,
            "agent_name": agent_name,
            "initial_prompt": initial_prompt,
            "created_at": datetime.now().isoformat(),
            "message_count": len(message_history),
        }
        with open(txt_path, "w") as f:
            json.dump(metadata, f, indent=2)
    elif txt_path.exists():
        # Update message count on subsequent saves
        try:
            with open(txt_path, "r") as f:
                metadata = json.load(f)
            metadata["message_count"] = len(message_history)
            metadata["last_updated"] = datetime.now().isoformat()
            with open(txt_path, "w") as f:
                json.dump(metadata, f, indent=2)
        except Exception:
            pass  # If we can't update metadata, no big deal


def _load_session_history(session_id: str) -> List[ModelMessage]:
    """Load session history from filesystem.

    Args:
        session_id: The session identifier (must be kebab-case)

    Returns:
        List of ModelMessage objects, or empty list if session doesn't exist

    Raises:
        ValueError: If session_id is not valid kebab-case format
    """
    # Validate session_id format before loading
    _validate_session_id(session_id)

    sessions_dir = _get_subagent_sessions_dir()
    pkl_path = sessions_dir / f"{session_id}.pkl"

    if not pkl_path.exists():
        return []

    try:
        with open(pkl_path, "rb") as f:
            return pickle.load(f)
    except Exception:
        # If pickle is corrupted or incompatible, return empty history
        return []


class AgentInfo(BaseModel):
    """Information about an available agent."""

    name: str
    display_name: str
    description: str


class ListAgentsOutput(BaseModel):
    """Output for the list_agents tool."""

    agents: List[AgentInfo]
    error: str | None = None


class AgentInvokeOutput(BaseModel):
    """Output for the invoke_agent tool."""

    response: str | None
    agent_name: str
    session_id: str | None = None
    error: str | None = None


class ParallelInvocation(BaseModel):
    """A single invocation request for parallel processing."""

    agent_name: str
    prompt: str
    session_id: str | None = None


class ParallelOutput(BaseModel):
    """Output for the invoke_agents_parallel tool."""

    results: List[AgentInvokeOutput]
    error: str | None = None


async def _execute_single_agent(
    agent_name: str, prompt: str, session_id: str | None = None
) -> AgentInvokeOutput:
    """Internal function to execute a single agent invocation.

    This contains the core logic extracted from invoke_agent to allow reuse
    in parallel execution.
    """
    from code_puppy.agents.agent_manager import load_agent

    # Validate user-provided session_id if given
    if session_id is not None:
        try:
            _validate_session_id(session_id)
        except ValueError as e:
            # Return error immediately if session_id is invalid
            group_id = generate_group_id("invoke_agent", agent_name)
            emit_error(str(e), message_group=group_id)
            return AgentInvokeOutput(response=None, agent_name=agent_name, error=str(e))

    # Generate a group ID for this execution
    group_id = generate_group_id("invoke_agent", agent_name)

    # Check if this is an existing session or a new one
    if session_id is not None:
        message_history = _load_session_history(session_id)
        is_new_session = len(message_history) == 0
    else:
        message_history = []
        is_new_session = True

    # Generate or finalize session_id
    if session_id is None:
        hash_suffix = _generate_session_hash_suffix()
        session_id = f"{agent_name}-session-{hash_suffix}"
    elif is_new_session:
        hash_suffix = _generate_session_hash_suffix()
        session_id = f"{session_id}-{hash_suffix}"

    # Emit structured invocation message via MessageBus
    bus = get_message_bus()
    bus.emit(
        SubAgentInvocationMessage(
            agent_name=agent_name,
            session_id=session_id,
            prompt=prompt,
            is_new_session=is_new_session,
            message_count=len(message_history),
        )
    )

    # Save current session context and set the new one for this sub-agent
    previous_session_id = get_session_context()
    set_session_context(session_id)

    try:
        # Load the specified agent config
        agent_config = load_agent(agent_name)

        # Get the current model
        model_name = agent_config.get_model_name()
        models_config = ModelFactory.load_config()

        if model_name not in models_config:
            raise ValueError(f"Model '{model_name}' not found in configuration")

        model = ModelFactory.get_model(model_name, models_config)

        # Create temporary agent instance
        instructions = agent_config.get_system_prompt()

        # Add AGENTS.md content to subagents
        puppy_rules = agent_config.load_puppy_rules()
        if puppy_rules:
            instructions += f"\n\n{puppy_rules}"

        # Apply prompt additions
        from code_puppy import callbacks
        from code_puppy.model_utils import prepare_prompt_for_model

        prompt_additions = callbacks.on_load_prompt()
        if len(prompt_additions):
            instructions += "\n" + "\n".join(prompt_additions)

        # Handle claude-code models
        prepared = prepare_prompt_for_model(
            model_name,
            instructions,
            prompt,
            prepend_system_to_user=is_new_session,
        )
        instructions = prepared.instructions
        prompt = prepared.user_prompt

        subagent_name = f"temp-invoke-agent-{session_id}"
        model_settings = make_model_settings(model_name)

        # Get MCP servers
        from code_puppy.mcp_ import get_mcp_manager

        mcp_servers = []
        mcp_disabled = get_value("disable_mcp_servers")
        if not (
            mcp_disabled and str(mcp_disabled).lower() in ("1", "true", "yes", "on")
        ):
            manager = get_mcp_manager()
            mcp_servers = manager.get_servers_for_agent()

        # Import display function
        from code_puppy.tools.display import display_non_streamed_result

        if get_use_dbos():
            from pydantic_ai.durable_exec.dbos import DBOSAgent

            temp_agent = Agent(
                model=model,
                instructions=instructions,
                output_type=str,
                retries=3,
                toolsets=[],
                history_processors=[agent_config.message_history_accumulator],
                model_settings=model_settings,
            )

            from code_puppy.tools import register_tools_for_agent

            agent_tools = agent_config.get_available_tools()
            register_tools_for_agent(temp_agent, agent_tools)

            dbos_agent = DBOSAgent(
                temp_agent,
                name=subagent_name,
            )
            temp_agent = dbos_agent
            subagent_mcp_servers = mcp_servers
        else:
            temp_agent = Agent(
                model=model,
                instructions=instructions,
                output_type=str,
                retries=3,
                toolsets=mcp_servers,
                history_processors=[agent_config.message_history_accumulator],
                model_settings=model_settings,
            )

            from code_puppy.tools import register_tools_for_agent

            agent_tools = agent_config.get_available_tools()
            register_tools_for_agent(temp_agent, agent_tools)
            subagent_mcp_servers = None

        # Run the agent task
        workflow_id = None
        if get_use_dbos():
            workflow_id = _generate_dbos_workflow_id(group_id)
            if subagent_mcp_servers:
                temp_agent._toolsets = temp_agent._toolsets + subagent_mcp_servers

            with SetWorkflowID(workflow_id):
                task = asyncio.create_task(
                    temp_agent.run(
                        prompt,
                        message_history=message_history,
                        usage_limits=UsageLimits(request_limit=get_message_limit()),
                    )
                )
                _active_subagent_tasks.add(task)
        else:
            task = asyncio.create_task(
                temp_agent.run(
                    prompt,
                    message_history=message_history,
                    usage_limits=UsageLimits(request_limit=get_message_limit()),
                )
            )
            _active_subagent_tasks.add(task)

        try:
            result = await task
        finally:
            _active_subagent_tasks.discard(task)
            if task.cancelled():
                if get_use_dbos() and workflow_id:
                    DBOS.cancel_workflow(workflow_id)

        response = result.output

        # Display result
        from code_puppy.agents.event_stream_handler import get_streaming_console

        display_non_streamed_result(
            content=response,
            console=get_streaming_console(),
            banner_text=f"\u2713 {agent_name.upper()} RESPONSE",
            banner_name="subagent_response",
        )

        updated_history = result.all_messages()

        _save_session_history(
            session_id=session_id,
            message_history=updated_history,
            agent_name=agent_name,
            initial_prompt=prompt if is_new_session else None,
        )

        bus.emit(
            SubAgentResponseMessage(
                agent_name=agent_name,
                session_id=session_id,
                response=response,
                message_count=len(updated_history),
            )
        )

        return AgentInvokeOutput(
            response=response, agent_name=agent_name, session_id=session_id
        )

    except Exception:
        error_msg = f"Error invoking agent '{agent_name}': {traceback.format_exc()}"
        emit_error(error_msg, message_group=group_id)
        return AgentInvokeOutput(
            response=None,
            agent_name=agent_name,
            session_id=session_id,
            error=error_msg,
        )

    finally:
        set_session_context(previous_session_id)


def register_list_agents(agent):
    """Register the list_agents tool with the provided agent.

    Args:
        agent: The agent to register the tool with
    """

    @agent.tool
    def list_agents(context: RunContext) -> ListAgentsOutput:
        """List all available sub-agents that can be invoked.

        Returns:
            ListAgentsOutput: A list of available agents with their names and display names.
        """
        # Generate a group ID for this tool execution
        group_id = generate_group_id("list_agents")

        from rich.text import Text

        from code_puppy.config import get_banner_color

        list_agents_color = get_banner_color("list_agents")
        emit_info(
            Text.from_markup(
                f"\n[bold white on {list_agents_color}] LIST AGENTS [/bold white on {list_agents_color}]"
            ),
            message_group=group_id,
        )

        try:
            from code_puppy.agents import get_agent_descriptions, get_available_agents

            # Get available agents and their descriptions from the agent manager
            agents_dict = get_available_agents()
            descriptions_dict = get_agent_descriptions()

            # Convert to list of AgentInfo objects
            agents = [
                AgentInfo(
                    name=name,
                    display_name=display_name,
                    description=descriptions_dict.get(name, "No description available"),
                )
                for name, display_name in agents_dict.items()
            ]

            # Accumulate output into a single string and emit once
            # Use Text.from_markup() to pass a Rich object that won't be escaped
            lines = []
            for agent_item in agents:
                lines.append(
                    f"- [bold]{agent_item.name}[/bold]: {agent_item.display_name}\n"
                    f"  [dim]{agent_item.description}[/dim]"
                )
            emit_info(Text.from_markup("\n".join(lines)), message_group=group_id)

            return ListAgentsOutput(agents=agents)

        except Exception as e:
            error_msg = f"Error listing agents: {str(e)}"
            emit_error(error_msg, message_group=group_id)
            return ListAgentsOutput(agents=[], error=error_msg)

    return list_agents


def register_invoke_agent(agent):
    """Register the invoke_agent tool with the provided agent.

    Args:
        agent: The agent to register the tool with
    """

    @agent.tool
    async def invoke_agent(
        context: RunContext, agent_name: str, prompt: str, session_id: str | None = None
    ) -> AgentInvokeOutput:
        """Invoke a specific sub-agent with a given prompt.

        Args:
            agent_name: The name of the agent to invoke
            prompt: The prompt to send to the agent
            session_id: Optional session ID for maintaining conversation memory across invocations.
        
        Returns:
            AgentInvokeOutput containing response and session details.
        """
        return await _execute_single_agent(agent_name, prompt, session_id)

    return invoke_agent


def register_invoke_agents_parallel(agent):
    """Register the invoke_agents_parallel tool with the provided agent.

    Args:
        agent: The agent to register the tool with
    """

    @agent.tool
    async def invoke_agents_parallel(
        context: RunContext, invocations: List[ParallelInvocation]
    ) -> ParallelOutput:
        """Invoke multiple sub-agents in parallel.

        This tool allows you to run multiple independent agent tasks at the same time.
        Useful for decomposing a large problem into sub-problems that can be solved concurrently.

        Args:
            invocations: A list of invocation requests, where each request contains:
                - agent_name: Name of the agent to invoke
                - prompt: The task description/prompt
                - session_id: Optional session ID (see invoke_agent documentation)

        Returns:
            ParallelOutput: Contains a list of results in the same order as the input invocations.
        """
        group_id = generate_group_id("invoke_agents_parallel")
        emit_info(
            f"Starting parallel execution of {len(invocations)} agents...",
            message_group=group_id,
        )

        try:
            # Create a list of awaitable tasks
            tasks = []
            for invoke in invocations:
                tasks.append(
                    _execute_single_agent(
                        invoke.agent_name, invoke.prompt, invoke.session_id
                    )
                )

            # Execute all tasks concurrently
            # return_exceptions=True ensures one failure doesn't crash the whole batch
            results = await asyncio.gather(*tasks, return_exceptions=True)

            processed_results = []
            for i, result in enumerate(results):
                if isinstance(result, Exception):
                    # Handle exceptions that might have escaped _execute_single_agent
                    error_msg = f"Parallel execution failed: {str(result)}"
                    agent_name = invocations[i].agent_name
                    processed_results.append(
                        AgentInvokeOutput(
                            response=None, agent_name=agent_name, error=error_msg
                        )
                    )
                else:
                    processed_results.append(result)

            return ParallelOutput(results=processed_results)

        except Exception as e:
            error_msg = f"Error in parallel execution: {str(e)}"
            emit_error(error_msg, message_group=group_id)
            return ParallelOutput(results=[], error=error_msg)

    return invoke_agents_parallel
