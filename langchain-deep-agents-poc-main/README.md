# Deep Agents POC v2 — Sub-Agents + Filesystem (SQLite)

Upgraded from v1 to demonstrate **all 4 main components** of Deep Agents:

| # | Component | How it's used |
|---|-----------|---------------|
| 1 | **Planning Tool** | `write_todos` creates step-by-step plans for complex queries |
| 2 | **Sub-Agents** | `task` tool delegates to schema explorer, SQL writer, validator |
| 3 | **System Prompt** | Detailed instructions for workflow, delegation, caching |
| 4 | **Filesystem** | `write_file` / `read_file` to cache schema & store results |

---

## Files
```
deep_agents_subagents_poc/
├── main_cli.py         # CLI app (sub-agents + filesystem + SQLite)
├── sales.db            # SQLite database (8 customers, 8 products, 14 orders)
├── requirements.txt
├── .env.example
└── README.md
```

---

## Setup (Windows PowerShell)
```powershell
cd deep_agents_subagents_poc
python -m venv venv
venv\Scripts\activate
python -m pip install -r requirements.txt
$env:OPENAI_API_KEY = "sk-..."
python main_cli.py
```

---

## What to Try

### Simple queries (single tool)
- `show me all tables`
- `show schema of customers`

### Filter queries (schema + SQL)
- `customers from Hyderabad`
- `orders placed in September 2024`

### Complex queries (planning + sub-agents + filesystem)
- `top 5 customers by total spending`
- `what products did Ravi Kumar order`
- `total revenue by city`
- `which product category generates the most revenue`
- `show customers who ordered more than 2 products`

### Follow-up queries (memory test)
- Ask: `customers from Hyderabad`
- Then: `now show only their names and emails`

---

## What to Observe

### 1. Planning (write_todos)
For complex queries, watch for:
```
📝 Planning: write_todos(...)
```

### 2. Sub-Agents (task)
For multi-step queries, watch for:
```
🤖 Sub-Agent: task(instructions="Explore schema...")
```

### 3. Filesystem (write_file / read_file)
After first schema exploration:
```
📁 File Op: write_file({"path": "schema_summary.txt", ...})
```
On subsequent queries:
```
📁 File Op: read_file({"path": "schema_summary.txt"})
```

### 4. SQL Validation
Before every execution:
```
🛡️ Validate: validate_sql({"sql_query": "SELECT ..."})
```

---

## Architecture (v2)

```
User Query
    |
    v
Main Agent (Orchestrator)
    |
    |--- write_todos (plan steps)
    |
    |--- task (sub-agent: schema explorer)
    |       |--- get_tables()
    |       |--- get_schema()
    |       |--- write_file("schema_summary.txt")
    |
    |--- task (sub-agent: SQL generator)
    |       |--- read_file("schema_summary.txt")
    |       |--- generates SQL
    |       |--- validate_sql()
    |
    |--- run_sql() (execute validated SQL)
    |
    |--- write_file("last_result.txt")
    |
    v
Final Answer + Explanation
```

---

## New in v2 (vs v1)

| Feature | v1 | v2 |
|---------|----|----|
| Planning | via prompt only | write_todos actively used |
| Sub-agents | not used | task tool delegates work |
| Filesystem | not used | schema caching + result storage |
| SQL validation | basic (SELECT check) | dedicated validate_sql tool |
| Sample data | 6 customers, 6 products, 8 orders | 8 customers, 8 products, 14 orders |
| Tool count | 3 | 4 (+ Deep Agents built-ins) |