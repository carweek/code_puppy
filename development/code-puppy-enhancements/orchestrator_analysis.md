# Code Puppy Orchestrator Enhancement Analysis

## 1. Requirement Analysis
The goal is to add an **Agent Orchestrator** capability to Code Puppy.
Specific Use Case:
- **Objective**: Build a Nuxt 4 application (Nitro, Nuxt UI, Prisma, Kysely).
- **Resources**: Three specific senior software engineering agents (MySQL Specialist, Full Stack Lead, Nuxt UI Specialist).
- **Orchestration**: The system must analyze requirements and delegate tasks to these agents, potentially executing them in parallel ("at the same time").

## 2. Current Architecture & Capabilities
### 2.1 Existing Agents
- **Planning Agent (`agent_planning.py`)**: Good for breaking down tasks but primarily outputs a text plan for the user to approve. It is not optimized for autonomous multi-agent execution.
- **Agent Creator (`agent_creator_agent.py`)**: Can create JSON-based agents.
- **Base Agent (`base_agent.py`)**: Foundation for all agents.

### 2.2 Existing Tools
- **`invoke_agent` (`agent_tools.py`)**: Allows one agent to call another.
  - **Limitation**: It is strictly sequential (`await task`). It cannot run multiple agents concurrently in its current form.
- **`list_agents`**: Allows agents to discover what other agents are available.

### 2.3 Gaps
1.  **Parallel Execution**: There is no mechanism for an agent to spawn multiple sub-agents and wait for all of them (scatter-gather pattern).
2.  **Autonomous Orchestration**: The Planning Agent stops at the "Plan" stage. We need an "Executor" or "Orchestrator" that takes the plan and drives it to completion.
3.  **Dynamic Agent Creation**: The orchestrator might need to define agents on the fly if they don't exist, matching the user's specific "Specialist" requirements.

## 3. Proposed Solution

### 3.1 New Agent: `OrchestratorAgent`
A new specialized agent (`code_puppy/agents/agent_orchestrator.py`) responsible for:
1.  **Decomposition**: Breaking high-level goals into sub-tasks.
2.  **Resource Management**: Identifying if the required specialized agents exist.
    -   If yes, use them.
    -   If no, create them (by generating JSON agent configs).
3.  **Execution**: Delegating tasks to these agents.
4.  **Synthesis**: Combining results from multiple agents into a cohesive output.

### 3.2 New Tool: `invoke_agents_parallel`
A new tool in `code_puppy/tools/agent_tools.py` that accepts a list of agent invocations.
-   **Input**: List of objects `{ agent_name, prompt, session_id (optional) }`.
-   **Behavior**: Uses `asyncio.gather` to run these invocations concurrently.
-   **Output**: A list of results corresponding to the input order.

### 3.3 Workflow for the User's Nuxt 4 Example
1.  **User**: "Build a Nuxt 4 app... I want 3 agents..."
2.  **Orchestrator**:
    -   Analyzes request.
    -   Checks `list_agents` for "MySQL Specialist", "Full Stack Lead", "Nuxt UI Specialist".
    -   **Self-Correction**: If they don't exist, Orchestrator creates `~/.code_puppy/agents/mysql-specialist.json`, etc., using `edit_file`.
    -   Defines work packages:
        -   *Task A (MySQL)*: Setup DB schema.
        -   *Task B (Nuxt UI)*: Setup basic layout.
        -   *Task C (Full Stack)*: Setup API scaffolding.
    -   Calls `invoke_agents_parallel([Task A, Task B, Task C])`.
    -   Receives results.
    -   Synthesizes and verifies.

## 4. Technical Implementation Details

### 4.1 `invoke_agents_parallel` Signature
```python
class ParallelInvocation(BaseModel):
    agent_name: str
    prompt: str
    session_id: str | None = None

class ParallelOutput(BaseModel):
    results: List[AgentInvokeOutput]
    error: str | None = None

@agent.tool
async def invoke_agents_parallel(context: RunContext, invocations: List[ParallelInvocation]) -> ParallelOutput:
    ...
```

### 4.2 `OrchestratorAgent` System Prompt
Must emphasize:
-   **Capability Discovery**: Check if agents exist first.
-   **Capability Creation**: Create missing agents if specific expertise is requested.
-   **Concurrency**: Identify independent tasks that can run in parallel.

## 5. Security & Safety
-   **Rate Limiting**: Running 3+ LLM agents in parallel might hit API rate limits (TPM/RPM). The tool should handle `429` errors gracefully or implement a semaphore/limit (e.g., max 3 concurrent).
-   **Context Window**: Merging results from 3 agents might exceed context limits. The Orchestrator should summarize results if they are large.

## 6. Next Steps
1.  Implement `invoke_agents_parallel` in `agent_tools.py`.
2.  Create `agent_orchestrator.py`.
3.  Register the new agent in `agent_manager.py` (or rely on auto-discovery).
4.  Test with a mock scenario.
