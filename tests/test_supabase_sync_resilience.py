from pathlib import Path
from unittest.mock import patch
import pytest

from src.data.database import DatabaseManager
from src.data.migrations import init_database_schema
from src.data.sync.supabase_sync import SupabaseSyncEngine, normalizar_valor_fecha, normalizar_valor_timestamp
from src.services.records_service import RecordsService


def test_normalizar_valor_fecha():
    assert normalizar_valor_fecha(None) is None
    assert normalizar_valor_fecha("-") is None
    assert normalizar_valor_fecha("") is None
    assert normalizar_valor_fecha("None") is None
    assert normalizar_valor_fecha("22/08/2026") == "2026-08-22"
    assert normalizar_valor_fecha("5/11/2026") == "2026-11-05"
    assert normalizar_valor_fecha("2026-11-05") == "2026-11-05"
    assert normalizar_valor_fecha("1¡4/08/2025") == "2025-08-14"


def test_normalizar_valor_timestamp():
    assert normalizar_valor_timestamp(None) is None
    assert normalizar_valor_timestamp("") is None
    assert normalizar_valor_timestamp("29/07/2026 09:41") == "2026-07-29T09:41:00"
    assert normalizar_valor_timestamp("2026-07-29 09:41:00") == "2026-07-29 09:41:00"


def test_vaciar_tablas_remotas(tmp_path: Path):
    db_path = tmp_path / "test_vaciar.sqlite"
    db = DatabaseManager(db_path)
    init_database_schema(db)
    engine = SupabaseSyncEngine(db, supabase_url="https://test.supabase.co", supabase_key="test-key")

    with patch("src.data.sync.supabase_sync.ejecutar_request_http") as mock_http:
        mock_http.return_value = (200, b"", {})
        vaciadas = engine.vaciar_tablas_remotas()
        assert vaciadas == 16
        assert mock_http.call_count == 16


def test_sync_outbox_sanitizacion_y_resiliencia(tmp_path: Path):
    db_path = tmp_path / "test_sync.sqlite"
    db = DatabaseManager(db_path)
    init_database_schema(db)
    svc = RecordsService(db)
    engine = SupabaseSyncEngine(db)

    # Encolar un payload malformado de prueba (reemplazos legado vacíos)
    with db.write_transaction() as conn:
        conn.execute(
            """INSERT INTO sync_outbox (tabla, registro_pk, operacion, payload_json, creado_en)
               VALUES ('novedad_reemplazos', '9999', 'UPDATE', '{"reemplazos": []}', '2026-11-05 12:00:00');"""
        )
        conn.execute(
            """INSERT INTO sync_outbox (tabla, registro_pk, operacion, payload_json, creado_en)
               VALUES ('novedades', '9999', 'UPDATE', '{"id": 9999, "fecha_inicio": "05/11/2026", "fecha_fin": "-", "tramos_count": 3}', '2026-11-05 12:00:00');"""
        )

    assert engine.outbox.contar_pendientes() == 2

    # Mock HTTP response de Supabase
    with patch("src.data.sync.supabase_sync.ejecutar_request_http") as mock_http:
        mock_http.return_value = (201, b'[{"id": 9999}]', {})
        enviados, recibidos = engine._ejecutar_sync(solo_push=True)

    # El registro huérfano '9999' de novedad_reemplazos debe descartarse sin error
    # y el registro de novedades debe enviarse sanitizado
    assert engine.outbox.contar_pendientes() == 0
    assert mock_http.called


def test_sync_outbox_normaliza_fecha_emision_ordenamientos(tmp_path: Path):
    import json

    db_path = tmp_path / "test_sync_ord.sqlite"
    db = DatabaseManager(db_path)
    init_database_schema(db)
    engine = SupabaseSyncEngine(db, supabase_url="https://test.supabase.co", supabase_key="test-key")

    payload = {
        "id": 1,
        "nro_orden": "ORD-2026-0001",
        "fecha_emision": "14/12/2026",
        "hora_emision": "13:28",
        "legajo_personal": 12345,
        "deleted_at": "",
    }
    with db.write_transaction() as conn:
        conn.execute(
            """INSERT INTO sync_outbox (tabla, registro_pk, operacion, payload_json, creado_en)
               VALUES ('ordenamientos', '1', 'INSERT', ?, '2026-12-14 13:28:53');""",
            (json.dumps(payload),),
        )

    with patch("src.data.sync.supabase_sync.ejecutar_request_http") as mock_http:
        mock_http.return_value = (201, b'[{"id": 1}]', {})
        enviados, _ = engine._ejecutar_sync(solo_push=True)

    assert enviados == 1
    assert engine.outbox.contar_pendientes() == 0
    assert mock_http.called
    sent_body = json.loads(mock_http.call_args.kwargs["data"].decode("utf-8"))
    assert sent_body[0]["fecha_emision"] == "2026-12-14"
    assert sent_body[0]["deleted_at"] is None

