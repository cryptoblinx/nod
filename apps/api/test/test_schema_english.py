"""Every table of the outreach schema has English names for itself, its columns, its constraints
and its indexes. Each rename task adds its tables to ENGLISH_TABLES; the last one makes the set
equal every table in the schema."""

import re

import pytest
from sqlalchemy import inspect

# Stems of Spanish words that no English identifier of nod should contain. Two stems are narrowed
# because an English word contains them:
#   instruc(?!tion)  keeps `instructions` (sequence_steps.instructions) from tripping `instruc`.
#   verific(?!ation) keeps `verification` (contacts.verification) from tripping `verific`.
# The last line of stems was added in task 9: agent_calls and job_runs use words (`modelo`,
# `comando`, `ultimo`) that the first list did not reach, and `activa(?!te)` spares `activate`.
# `persona` stays plain; narrow it only when a real English column such as `personal_*` needs it.
SPANISH = re.compile(
    r"(?i)(estado|nombre|campana|correo|creado|actualizado|motivo|asunto|cuerpo|"
    r"aprobad|enviad|programad|borrador|limite|ventana|dias|zona|idioma|firma|"
    r"direccion|empresa|texto|fecha|tipo|valor|paso|variante|espera|instruc(?!tion)|"
    r"respuesta|clasific|atendid|nivel|accion|intentos|verific(?!ation)|cargo|fuente|"
    r"pais|baja|rebote|suprim|leccion|origen|archivo|filas|resultado|"
    r"puesto|enlace|ciudad|persona|recibido|desde|cambio|propuesta|congelado|"
    r"modelo|comando|entrada|salida|coste|ultimo|vence|muestra|rehacer|problema|importe|notas|"
    r"activa(?!te))"
)

ENGLISH_TABLES: set[str] = {
    "users",
    "sessions",
    "audit_events",
    "settings",
    "gate_items",
    "worker_heartbeat",
    "mailboxes",
    "footers",
    "campaigns",
    "sequences",
    "sequence_steps",
    "leads",
    "contacts",
    "lead_imports",
    "lead_import_rows",
    "suppression",
    "messages",
    "send_counters",
    "replies",
    "outcomes",
    "autonomy",
    "lessons",
    "agent_calls",
    "job_runs",
}


def tables_in(engine, schema: str) -> list[str]:
    return inspect(engine).get_table_names(schema=schema)


def columns_of(engine, schema: str, table: str) -> list[str]:
    return [column["name"] for column in inspect(engine).get_columns(table, schema=schema)]


def checks_and_indexes_of(engine, schema: str, table: str) -> list[str]:
    inspector = inspect(engine)
    names = [check["name"] for check in inspector.get_check_constraints(table, schema=schema)]
    names += [index["name"] for index in inspector.get_indexes(table, schema=schema)]
    names += [unique["name"] for unique in inspector.get_unique_constraints(table, schema=schema)]
    names += [fk["name"] for fk in inspector.get_foreign_keys(table, schema=schema)]
    primary_key = inspector.get_pk_constraint(table, schema=schema)
    return [name for name in (*names, primary_key["name"]) if name]


@pytest.mark.parametrize("table", sorted(ENGLISH_TABLES))
def test_table_has_no_spanish_identifiers(engine, table):
    names = [
        table,
        *columns_of(engine, "outreach", table),
        *checks_and_indexes_of(engine, "outreach", table),
    ]
    assert [name for name in names if SPANISH.search(name)] == []


def test_every_outreach_table_is_checked(engine):
    assert ENGLISH_TABLES == set(tables_in(engine, "outreach")) - {"alembic_version"}
