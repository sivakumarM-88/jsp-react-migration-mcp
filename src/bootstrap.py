"""Runtime bootstrap helpers shared by CLI, coordinator, MCP server, and tests.

Keeps construction of the full object graph (Settings → DB → KB → Index →
Metrics → AgentContext) in a single place. There is no LLM client in
the runtime: LLM reasoning is the client's job (Copilot Chat via MCP).
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .agents.base import AgentContext
from .config import Settings, load_settings
from .db.connection import init_db, open_connection
from .db.repository import Repository
from .kb.component_index import ComponentIndex
from .kb.loader import load_knowledge_base
from .kb.models import KnowledgeBase
from .observability.logger import configure_logging
from .observability.metrics import MetricsBuffer


@dataclass
class Runtime:
    settings: Settings
    conn: sqlite3.Connection
    repo: Repository
    kb: KnowledgeBase
    index: ComponentIndex
    metrics: MetricsBuffer
    logger: logging.Logger
    run_id: int | None = None

    def to_agent_context(self) -> AgentContext:
        return AgentContext(
            settings=self.settings,
            repo=self.repo,
            kb=self.kb,
            index=self.index,
            metrics=self.metrics,
            logger=self.logger,
            run_id=self.run_id,
        )

    def close(self) -> None:
        try:
            self.metrics.flush()
        except Exception:  # noqa: BLE001 — closing must be tolerant
            pass
        try:
            self.conn.close()
        except Exception:  # noqa: BLE001
            pass


def bootstrap(
    *,
    config_file: Path | None = None,
    strict_kb: bool = True,
) -> Runtime:
    """Build the full runtime object graph.

    ``strict_kb=False`` lets the CLI continue even when the KB has
    non-fatal warnings — useful for ``doctor`` and ``kb-check``.
    """
    settings = load_settings(config_file)
    settings.ensure_dirs()
    configure_logging(
        logs_dir=settings.logs_path,
        level=settings.log_level,
        json_to_file=settings.log_json,
    )
    init_db(settings.db_file)
    conn = open_connection(settings.db_file)
    repo = Repository(conn)

    kb_result = load_knowledge_base(settings.kb_path, strict=strict_kb)
    kb = kb_result.knowledge_base
    index = ComponentIndex.build(kb)

    metrics = MetricsBuffer(repo=repo)
    logger = logging.getLogger("migration")

    return Runtime(
        settings=settings,
        conn=conn,
        repo=repo,
        kb=kb,
        index=index,
        metrics=metrics,
        logger=logger,
    )
