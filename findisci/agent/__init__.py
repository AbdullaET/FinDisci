"""FinDisci's agent layer: read-only data tools, the weekly review agent, the
adviser and the MCP server.

Nothing in this package writes to transactions, rules or goals. The agents read
through ``data.py``, and the only things they save are their own words: weekly
reviews and adviser answers.
"""
