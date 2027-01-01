"""Derive only invalidated business views. No scheduler, source fetch or production writer."""
from functools import lru_cache

from . import increment_sources, increment_timeline, project_lifecycle
from .storage import checksum


def timeline(conn, tracking, board, journal, sequence, at, *, blocked=()):
    """A single transaction fixes the old dependencies even if an agenda changes later."""
    catalog = project_lifecycle.Catalog(conn, tracking=tracking)
    inputs = increment_timeline.dependencies(conn, tracking, board, catalog.meetings)
    manual = increment_timeline.corrections(tracking)
    result = {"timeline": {}, "stage": {}, "corrections": {}}
    failures, changed = [], []
    for topic in catalog.topics():
        if topic in blocked:
            failures.append((topic, "source"))
            continue

        @lru_cache(maxsize=1)
        def build():
            changed.append(topic)
            return increment_timeline.project(catalog.build(topic))

        dependency = inputs(topic)
        for name in result:
            def digest():
                if name == "corrections":
                    return manual.get(topic, {})
                return build()[name]

            outcome = increment_sources.project(journal, name, topic, sequence, at, dependency, digest)
            if outcome.status()["business"] != "current":
                failures.append((topic, name))
                continue
            merge(result[name], journal.rows(name, topic))
    return result, failures, changed


def merge(destination, rows):
    if rows.keys() & destination.keys():
        raise ValueError("overlapping business identity")
    destination.update(rows)


def source_rows(topics):
    """One stable entry per Talk ID, including restricted markers."""
    from .evidence_store import source_key
    rows = {}
    for (topic, floor, rev), post in topics.items():
        key = source_key("talk", topic, str(post["post_id"]))
        if key in rows or post["revision"] != rev:
            raise ValueError("duplicate or mismatched Talk locator")
        rows[key] = checksum([topic, floor, post])
    return rows
