# Implementation Plan: Agent Orchestrator

## Phase 1: Core Tooling (`invoke_agents_parallel`) - ✅ COMPLETED

**File**: `code_puppy/tools/agent_tools.py`

1.  **Define Pydantic Models**: ✅
    -   `ParallelInvocation`: Model for a single task.
    -   `ParallelOutput`: Model for the aggregated results.
2.  **Implement `invoke_agents_parallel` function**: ✅
    -   Refactored `invoke_agent` to `_execute_single_agent`.
    -   Implemented `invoke_agents_parallel` using `asyncio.gather`.
3.  **Register Tool**: ✅
    -   Updated `code_puppy/tools/__init__.py`.

## Phase 2: Orchestrator Agent (`agent_orchestrator.py`) - ✅ COMPLETED

**File**: `code_puppy/agents/agent_orchestrator.py`

1.  **Class Definition**: ✅
    -   Inherit `BaseAgent`.
    -   Name: `agent-orchestrator`.
    -   Tools: `list_files`, `read_file`, `edit_file`, `grep`, `list_agents`, `invoke_agent`, `invoke_agents_parallel`, `agent_share_your_reasoning`.
2.  **System Prompt**: ✅
    -   Instructions on how to decompose problems.
    -   Instructions on how to manage "Virtual Teams" (creating agents if they don't exist).
    -   Instructions on using parallel execution for efficiency.

## Phase 3: Integration & Testing - ✅ VERIFIED

1.  **Verification Scripts**:
    -   `development/code-puppy-enhancements/verify_orchestrator.py`: Verified agent class structure.
    -   `development/code-puppy-enhancements/verify_tool_registry.py`: Verified tool registration.

## Phase 4: Dynamic Agent Creation Support - ✅ IMPLEMENTED via PROMPT

The Orchestrator's system prompt now includes the full JSON schema for agents and explicit instructions on where to save them (`~/.code_puppy/agents/`). This enables it to create new specialized agents on demand without needing new hardcoded tools.

## Usage
To use the new Orchestrator:
1.  Run Code Puppy.
2.  Switch to orchestrator: `/agent agent-orchestrator`.
3.  Give it a complex task: "Build a Nuxt 4 app with 3 specialized agents..."
