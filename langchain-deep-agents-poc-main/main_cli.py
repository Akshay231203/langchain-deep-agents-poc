#!/usr/bin/env python3
"""
================================================================
  Deep Agents POC v2 — Sub-Agents + Filesystem
  Mini NL-to-SQL Assistant (SQLite)
================================================================

UPGRADE from v1:
  - Sub-Agents: Main agent can delegate to specialized sub-agents
    via Deep Agents' built-in `task` tool:
      * schema_explorer  — discovers tables & columns
      * sql_generator    — writes SQL queries
      * sql_validator    — checks SQL safety before execution

  - Filesystem: Agent explicitly uses Deep Agents' built-in file
    tools (write_file, read_file) to cache schema info so it
    doesn't re-query the DB every time.

  - New tool: validate_sql() — checks SQL for destructive ops,
    enforces LIMIT, and validates syntax.

Run:
  1) pip install -r requirements.txt
  2) $env:OPENAI_API_KEY="sk-..."
  3) python main_cli.py

Try:
  - show me all tables
  - customers from Hyderabad
  - top 5 customers by total spending
  - what products did Ravi Kumar order
  - total revenue by city
  - orders placed in September 2024
"""

import os
import sqlite3
import asyncio
from typing import List

from dotenv import load_dotenv
load_dotenv()

from deepagents import create_deep_agent
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore


# ================================================================
# CONFIG
# ================================================================

DB_PATH = os.getenv("SQLITE_DB_PATH", "sales.db")


# ================================================================
# HELPERS
# ================================================================

def _connect():
    """Create a SQLite connection."""
    return sqlite3.connect(DB_PATH)


def _format_rows(columns: List[str], rows: List[tuple], max_rows: int = 50) -> str:
    """Pretty-print rows as a text table."""
    rows = rows[:max_rows]
    if not rows:
        return "(0 rows)"
    str_rows = [["" if v is None else str(v) for v in r] for r in rows]
    widths = [len(c) for c in columns]
    for r in str_rows:
        for i, v in enumerate(r):
            widths[i] = max(widths[i], len(v))
    def fmt(r):
        return "| " + " | ".join(v.ljust(widths[i]) for i, v in enumerate(r)) + " |"
    sep = "|-" + "-|-".join("-" * w for w in widths) + "-|"
    out = [fmt(columns), sep] + [fmt(r) for r in str_rows]
    return "\n".join(out) + f"\n({len(rows)} rows)"


def normalize_content(content) -> str:
    """Safely convert message content (str or list) to a printable string."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
            else:
                parts.append(str(item))
        return "\n".join(parts)
    return str(content)


def safe_print_final_answer(messages) -> None:
    """Print the last assistant message from the response."""
    if not messages:
        return
    for msg in reversed(messages):
        if getattr(msg, "role", None) == "assistant":
            text = normalize_content(getattr(msg, "content", ""))
            if text:
                print("\n" + text)
            return
    text = normalize_content(getattr(messages[-1], "content", ""))
    if text:
        print("\n" + text)


# ================================================================
# TOOLS (4 tools — all work on real SQLite)
# ================================================================

@tool
def get_tables() -> str:
    """List all tables in the SQLite database.
    Returns table names. Use this first to discover what data is available."""
    with _connect() as conn:
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name;")
        tables = [r[0] for r in cur.fetchall()]
    return "Available tables:\n" + "\n".join(f"  - {t}" for t in tables)


@tool
def get_schema(table_name: str) -> str:
    """Get columns, types, and constraints for a specific table.
    Use this to understand a table's structure before writing SQL.
    Args:
        table_name: Name of the table to inspect.
    """
    t = (table_name or "").strip()
    if not t:
        return "Error: provide a table name."
    with _connect() as conn:
        cur = conn.cursor()
        try:
            cur.execute(f"PRAGMA table_info({t});")
            rows = cur.fetchall()
        except sqlite3.Error as e:
            return f"Error: {e}"
    if not rows:
        return f"Table '{t}' not found. Use get_tables() first."
    lines = [f"TABLE {t}"]
    for cid, name, ctype, notnull, dflt, pk in rows:
        flags = []
        if pk: flags.append("PK")
        if notnull: flags.append("NOT NULL")
        flag_str = (" (" + ", ".join(flags) + ")") if flags else ""
        lines.append(f"  - {name} {ctype}{flag_str}")

    # Also show sample rows (first 3) so agent understands data format
    try:
        with _connect() as conn2:
            cur2 = conn2.cursor()
            cur2.execute(f"SELECT * FROM {t} LIMIT 3;")
            sample = cur2.fetchall()
            if sample:
                lines.append(f"\nSample rows (first 3):")
                for row in sample:
                    lines.append(f"  {row}")
    except:
        pass

    return "\n".join(lines)


@tool
def validate_sql(sql_query: str) -> str:
    """Validate a SQL query BEFORE executing it.
    Checks for:
      - Destructive operations (DELETE, DROP, UPDATE, INSERT, ALTER, TRUNCATE)
      - Missing LIMIT clause
      - Basic syntax errors (via EXPLAIN)
    Returns 'SAFE' if OK, or an error description.
    Args:
        sql_query: The SQL query to validate.
    """
    q = (sql_query or "").strip().rstrip(";")
    if not q:
        return "INVALID: Empty query."

    # Check for destructive keywords
    first_word = q.split()[0].upper()
    destructive = {"DELETE", "DROP", "UPDATE", "INSERT", "ALTER", "TRUNCATE", "CREATE"}
    if first_word in destructive:
        return f"BLOCKED: '{first_word}' queries are not allowed. Only SELECT is permitted."

    if first_word != "SELECT":
        return f"BLOCKED: Only SELECT queries allowed. Got '{first_word}'."

    # Check for LIMIT
    has_limit = "limit" in q.lower()
    limit_warning = "" if has_limit else " WARNING: No LIMIT clause. Consider adding LIMIT to avoid large results."

    # Syntax check via EXPLAIN
    try:
        with _connect() as conn:
            cur = conn.cursor()
            cur.execute(f"EXPLAIN {q};")
    except sqlite3.Error as e:
        return f"SYNTAX ERROR: {e}\nSQL: {q}"

    return f"SAFE: Query is valid and safe to execute.{limit_warning}"


@tool
def run_sql(sql_query: str) -> str:
    """Execute a SELECT query against SQLite and return formatted results.
    IMPORTANT: Only call this AFTER validate_sql has returned 'SAFE'.
    Auto-adds LIMIT 50 if no LIMIT is present.
    Args:
        sql_query: The SQL SELECT query to execute.
    """
    q = (sql_query or "").strip().rstrip(";")
    if not q:
        return "Error: Empty query."

    first_word = q.split()[0].lower()
    if first_word != "select":
        return "Error: Only SELECT queries allowed."

    if "limit" not in q.lower():
        q = q + " LIMIT 50"

    with _connect() as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        try:
            cur.execute(q)
            rows = cur.fetchall()
        except sqlite3.Error as e:
            return f"SQL Error: {e}\nSQL: {q}"

    if not rows:
        return f"OK (0 rows returned)\nSQL: {q}"

    columns = rows[0].keys()
    data = [tuple(r) for r in rows]
    return f"SQL: {q}\n" + _format_rows(list(columns), data)


# ================================================================
# CREATE DEEP AGENT (with Sub-Agents + Filesystem instructions)
# ================================================================

def create_agent():
    """
    Creates the main Deep Agent with:
      - 4 custom tools (get_tables, get_schema, validate_sql, run_sql)
      - Deep Agents built-in tools (write_todos, task, ls, read_file, write_file, etc.)
      - System prompt that teaches:
          * Planning workflow
          * Sub-agent delegation via `task` tool
          * Filesystem usage for caching schema
    """

    # ──────────────────────────────────────────────
    # SYSTEM PROMPT (the brain's instruction manual)
    # ──────────────────────────────────────────────

    system_prompt = """You are a powerful SQL assistant for a sales database (SQLite).
You have access to custom tools AND Deep Agents built-in tools.

================================================================
AVAILABLE CUSTOM TOOLS:
================================================================
1) get_tables()            — List all tables in the database
2) get_schema(table_name)  — Get columns/types/sample for a table
3) validate_sql(sql_query) — Check if SQL is safe before running
4) run_sql(sql_query)      — Execute SQL and get results

================================================================
PLANNING (use write_todos for complex queries):
================================================================
For multi-step questions, ALWAYS create a plan first using write_todos.
Example plan for "top 5 customers by spending":
  - Check available tables
  - Get schema for customers and orders
  - Write JOIN + SUM + ORDER BY SQL
  - Validate SQL safety
  - Execute SQL
  - Explain results

================================================================
SUB-AGENTS (use the `task` tool to delegate work):
================================================================
You can delegate specific subtasks to sub-agents using the `task` tool.
This keeps your context clean and each sub-agent focuses on one job.

USE SUB-AGENTS WHEN:
  - Query requires exploring multiple tables (delegate schema exploration)
  - Query is complex (delegate SQL writing to a specialist)
  - You want to validate SQL separately before executing

HOW TO USE `task` tool:
  task(instructions="Explore the schema of customers and orders tables. 
       Use get_tables and get_schema tools. Return a summary of columns 
       and their types.")

The sub-agent will:
  - Get its own clean context window
  - Have access to the same tools
  - Return a summary back to you

SUB-AGENT PATTERNS:
  a) Schema Explorer:
     task(instructions="Use get_tables and get_schema to discover all 
          tables and their columns. Save the schema summary using 
          write_file to 'schema_summary.txt'.")

  b) SQL Writer:
     task(instructions="Given these tables and columns: [paste schema], 
          write a SQL query to find top 5 customers by total spending. 
          Then use validate_sql to check it.")

  c) SQL Validator:
     task(instructions="Validate this SQL query: [paste SQL]. 
          Use validate_sql tool and report if it is safe.")

================================================================
FILESYSTEM (use read_file / write_file to cache info):
================================================================
You have access to file tools: ls, read_file, write_file, edit_file, glob, grep.

USE FILESYSTEM FOR:
  1) CACHING SCHEMA: After exploring schema, save it:
       write_file("schema_summary.txt", "customers: id, name, email, city...")
     Before re-exploring, check if cached:
       read_file("schema_summary.txt")

  2) STORING RESULTS: Save important query results:
       write_file("last_query_result.txt", "top 5 customers: ...")

  3) TRACKING QUERIES: Keep a log of executed queries:
       write_file("query_log.txt", "Q1: SELECT COUNT(*) FROM customers...")

WHY USE FILESYSTEM:
  - Avoids re-calling get_schema for every query
  - Keeps your context window clean
  - Sub-agents can read files saved by other sub-agents

================================================================
WORKFLOW (follow in order):
================================================================
1) PLAN: Create a todo list using write_todos (for complex queries)
2) CHECK CACHE: Try read_file("schema_summary.txt") first
3) DISCOVER: If no cache, use get_tables + get_schema
4) CACHE: Save schema using write_file("schema_summary.txt", ...)
5) GENERATE: Write a SQL query
6) VALIDATE: Use validate_sql to check safety
7) EXECUTE: Use run_sql (only after validation passes)
8) EXPLAIN: Explain results in simple language
9) SAVE: Store results using write_file if useful for follow-ups

================================================================
RULES:
================================================================
- Stay focused on the user question. Do NOT run unrelated queries.
- Prefer SIMPLE queries. Avoid unnecessary JOINs.
- ALWAYS validate SQL before executing.
- ALWAYS use LIMIT in queries.
- Only SELECT queries are allowed.
- For complex multi-table queries, consider delegating to sub-agents.
- Use cached schema when available instead of re-querying.
- If user question is ambiguous, ask ONE clarification question.
"""

    model_name = os.getenv("OPENAI_MODEL", "openai:gpt-4o-mini")

    return create_deep_agent(
        model=model_name,

        # Your 4 custom tools (additive to Deep Agents built-ins)
        tools=[get_tables, get_schema, validate_sql, run_sql],

        # System prompt with planning + sub-agent + filesystem instructions
        system_prompt=system_prompt,

        # Session memory: remembers within this conversation thread
        checkpointer=MemorySaver(),

        # Long-term storage: data beyond conversation scope
        store=InMemoryStore(),
    )


# ================================================================
# CLI LOOP
# ================================================================

async def main():
    # Validate setup
    if not os.getenv("OPENAI_API_KEY"):
        print("=" * 60)
        print("  ERROR: OPENAI_API_KEY is not set.")
        print("  PowerShell:  $env:OPENAI_API_KEY='sk-...'")
        print("  Or create .env with: OPENAI_API_KEY=sk-...")
        print("=" * 60)
        return

    if not os.path.exists(DB_PATH):
        print(f"ERROR: SQLite DB not found: {DB_PATH}")
        return

    print("=" * 60)
    print("  Deep Agents POC v2 — Sub-Agents + Filesystem (SQLite)")
    print("=" * 60)
    print(f"  DB: {os.path.abspath(DB_PATH)}")
    print()
    print("  NEW in v2:")
    print("    - Sub-agents via `task` tool (schema explorer, SQL writer)")
    print("    - Filesystem caching (schema saved to files)")
    print("    - SQL validation tool (safety checks before execution)")
    print()
    print("  Try:")
    print("    - show me all tables")
    print("    - customers from Hyderabad")
    print("    - top 5 customers by total spending")
    print("    - what products did Ravi Kumar order")
    print("    - total revenue by city")
    print("    - which product category generates the most revenue")
    print()
    print("  Type 'quit' to stop.")
    print("=" * 60)

    agent = create_agent()
    config = {"configurable": {"thread_id": "v2-session-1"}}

    while True:
        user_input = input("\nYou: ").strip()
        if not user_input:
            continue
        if user_input.lower() in ("quit", "exit", "q"):
            print("\nBye! 👋")
            break

        print("\nAgent: (thinking...)")
        print("-" * 40)

        try:
            response = await agent.ainvoke(
                {"messages": [{"role": "user", "content": user_input}]},
                config=config,
            )

            messages = response.get("messages", [])

            # Show tool calls and results (debug + demo)
            for msg in messages:
                if hasattr(msg, "tool_calls") and msg.tool_calls:
                    for tc in msg.tool_calls:
                        name = tc["name"]
                        args = tc.get("args", {})
                        # Color-code different tool types
                        if name == "task":
                            print(f"  🤖 Sub-Agent: task({str(args)[:120]}...)")
                        elif name in ("write_file", "read_file", "ls", "edit_file"):
                            print(f"  📁 File Op: {name}({str(args)[:100]})")
                        elif name == "write_todos":
                            print(f"  📝 Planning: write_todos({str(args)[:100]})")
                        elif name == "validate_sql":
                            print(f"  🛡️ Validate: validate_sql({str(args)[:100]})")
                        else:
                            print(f"  🔧 Tool: {name}({str(args)[:100]})")

                if getattr(msg, "type", None) == "tool":
                    preview = normalize_content(getattr(msg, "content", ""))[:160]
                    if preview:
                        print(f"  📄 Result: {preview}...")

            safe_print_final_answer(messages)

        except Exception as e:
            print("\n❌ Error:", repr(e))
            print("Troubleshoot:")
            print("  - Check OPENAI_API_KEY")
            print("  - Try: $env:OPENAI_MODEL='openai:gpt-4o-mini'")


if __name__ == "__main__":
    asyncio.run(main())