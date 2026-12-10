"""Pruebas automatizadas para Sábana Descendente y Ascendente (PC), enlaces SOFSE y exportación Excel."""

from __future__ import annotations

from pathlib import Path

import openpyxl

from src.data.database import DatabaseManager
from src.data.migrations import init_database_schema
from src.services.excel_service import ExcelService
from src.services.records_service import RecordsService


def _preparar_entorno(tmp_path: Path):
    db = DatabaseManager(tmp_path / "sabana_test.sqlite", journal_mode="WAL")
    init_database_schema(db)
    rs = RecordsService(db)
    xs = ExcelService(db)
    return db, rs, xs


def _sembrar_datos_sabana(db: DatabaseManager) -> None:
    with db.write_transaction() as conn:
        # Empleados (Conductores y Guardas)
        empleados = [
            (1001, "GALVEZ RUBEN", "Conductor Eléctrico", "PC", "317", "Domingo", 1, "2026-12-10 00:00:00"),
            (1002, "FERREYRA CARLOS", "Conductor Eléctrico", "PC", "318", "Domingo", 1, "2026-12-10 00:00:00"),
            (1003, "ARES MARCELO", "Conductor Eléctrico", "PC", "534", "Domingo", 1, "2026-12-10 00:00:00"),
            (2001, "SALLAS PEDRO", "Guarda Eléctrico", "PC", "70", "Domingo", 1, "2026-12-10 00:00:00"),
            (2002, "ALVAREZ LUIS", "Guarda Eléctrico", "PC", "736", "Domingo", 1, "2026-12-10 00:00:00"),
            (2003, "RELEVO CICLO", "Conductor Eléctrico", "PC", "CICLO 1", "Domingo", 1, "2026-12-10 00:00:00"),
        ]
        conn.executemany(
            """INSERT INTO empleados (legajo, apellidos_nombres, especialidad, dotacion, turnos, franco, activo, actualizado_en)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?);""",
            empleados,
        )

        # Novedad descubierta para legajo 1002 (turno 318) y novedad con relevo para 1001 (turno 317)
        conn.execute(
            """INSERT INTO novedades (id, registrado_en, legajo, apellidos_nombres, especialidad, dotacion,
                                      turnos, franco, novedad, fecha_inicio, fecha_fin, referencia_estacion,
                                      supervisor, activo)
               VALUES (1, '2026-12-10 00:00:00', 1001, 'GALVEZ RUBEN', 'Conductor Eléctrico', 'PC',
                       '317', 'Domingo', 'ENFERMEDAD', '2026-12-10', '2026-12-12', 'PC', 'SUP', 1);"""
        )
        conn.execute(
            """INSERT INTO novedad_reemplazos (novedad_id, legajo_reemplazo, apellidos_nombres_reemplazo,
                                               turnos_reemplazo, fecha_inicio, fecha_fin, activo, creado_en)
               VALUES (1, 2003, 'RELEVO CICLO', 'CICLO 1', '2026-12-10', '2026-12-12', 1, '2026-12-10 00:00:00');"""
        )
        conn.execute(
            """INSERT INTO novedades (id, registrado_en, legajo, apellidos_nombres, especialidad, dotacion,
                                      turnos, franco, novedad, fecha_inicio, fecha_fin, referencia_estacion,
                                      supervisor, activo)
               VALUES (2, '2026-12-10 00:00:00', 1002, 'FERREYRA CARLOS', 'Conductor Eléctrico', 'PC',
                       '318', 'Domingo', 'AUSENTE', '2026-12-10', '2026-12-10', 'PC', 'SUP', 1);"""
        )

        # Turnos de itinerario (H = Hábil)
        turnos = [
            (1, "317", "H", "317", None, "FIJO", "PC", "Conductor", "00:00", "06:00", "DIC25"),
            (2, "318", "H", "318", None, "FIJO", "PC", "Conductor", "00:00", "06:00", "DIC25"),
            (3, "534", "H", "534", None, "FIJO", "PC", "Conductor", "03:30", "09:30", "DIC25"),
            (4, "70", "H", "70", None, "FIJO", "PC", "Guarda", "00:00", "06:00", "DIC25"),
            (5, "736", "H", "736", None, "FIJO", "PC", "Guarda", "03:30", "09:30", "DIC25"),
        ]
        conn.executemany(
            """INSERT INTO turnos_itinerario
               (id, codigo_turno, regimen, turno_base, subindice, tipo_turno, deposito_base, rol,
                toma_servicio, deje_servicio, itinerario_vigente, activo)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1);""",
            turnos,
        )

        # Vueltas:
        # - Tren 4030 llega a PC 00:30 (Conductor 317 A Cargo, Conductor 318 PAS. tramo LP->OA 00:15, Guarda 70 A Cargo)
        # - Tren 7402 llega a PC 04:00 (Conductor 534 A Cargo, Guarda 736 A Cargo)
        # - Tren 5307 sale de PC 04:34 (Conductor 534 vuelta 2, Guarda 736 vuelta 2)
        # - Tren 1121 sale de PC 23:30 (Conductor 317 vuelta 2)
        vueltas = [
            # Turno 317
            (1, 1, "", "4030", "LP", "23:10", "PC", "00:30", ""),
            (1, 2, "", "1121", "PC", "23:30", "BOS", "00:24", ""),
            # Turno 318 (viaja como pasajero en tren 4030 tramo intermedio LP -> OA)
            (2, 1, "PAS.", "4030", "LP", "23:10", "OA", "00:15", "Baja en OA"),
            # Turno 534
            (3, 1, "", "7402", "LLV", "03:20", "PC", "04:00", ""),
            (3, 2, "", "5307", "PC", "04:34", "AK", "05:30", ""),
            # Turno 70 (Guarda)
            (4, 1, "", "4030", "LP", "23:10", "PC", "00:30", ""),
            (4, 2, "PS", "1321", "PC", "00:50", "LP", "02:00", ""),
            # Turno 736 (Guarda)
            (5, 1, "", "7402", "LLV", "03:20", "PC", "04:00", ""),
            (5, 2, "", "5307", "PC", "04:34", "AK", "05:30", ""),
        ]
        conn.executemany(
            """INSERT INTO turnos_vueltas
               (turno_id, nro_vuelta, ref, nro_tren, origen, hora_salida, destino, hora_llegada, observaciones_tramo)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);""",
            vueltas,
        )


def test_sabana_descendente_y_ascendente_con_cobertura_y_pasajeros(tmp_path: Path):
    db, rs, xs = _preparar_entorno(tmp_path)
    _sembrar_datos_sabana(db)

    # 1. Sábana Descendente (Llegadas a PC)
    filas_desc = rs.generar_sabana_pc(
        fecha_target_iso="2026-12-10",
        sentido="DESC",
        tipo_dia="HABIL",
        itinerarios=["DIC25"],
    )
    # Tren 4030 (00:30): 317 (A Cargo), 70 (A Cargo), 318 (PAS. tramo LP->OA) -> 3 filas unificadas
    # Tren 7402 (04:00): 534 (A Cargo), 736 (A Cargo) -> 2 filas unificadas
    assert len(filas_desc) == 5
    assert [f["nro_tren"] for f in filas_desc] == ["4030", "4030", "4030", "7402", "7402"]
    assert [f["cond_turno"] for f in filas_desc[:3]] == ["317", "70", "318"]

    # Fila 0: Tren 4030 A Cargo (317 relevado)
    assert filas_desc[0]["tren_display"] == "4030"
    assert filas_desc[0]["hora_pc"] == "00:30"
    assert filas_desc[0]["cond_turno"] == "317"
    assert filas_desc[0]["cond_condicion"] == "A Cargo"
    assert filas_desc[0]["cond_alerta"] == "RELEVO"
    assert "RELEVO CICLO" in filas_desc[0]["cond_nombre"]
    assert filas_desc[0]["cond_enlace_tren"] == "1121"
    assert filas_desc[0]["cond_enlace_hora"] == "23:30"

    # Fila 1: Tren 4030 A Cargo (70 titular)
    assert filas_desc[1]["tren_display"] == ""
    assert filas_desc[1]["cond_turno"] == "70"
    assert filas_desc[1]["cond_enlace_tren"] == "PAS. 1321"

    # Fila 2: Tren 4030 Pasajero tramo intermedio (318 Descubierto, baja en OA 00:15, luego Deje)
    assert filas_desc[2]["tren_display"] == ""
    assert filas_desc[2]["hasta"] == "OA"
    assert filas_desc[2]["hora_tramo"] == "00:15"
    assert filas_desc[2]["cond_turno"] == "318"
    assert filas_desc[2]["cond_condicion"] == "PAS."
    assert filas_desc[2]["cond_alerta"] == "DESCUBIERTO"
    assert filas_desc[2]["cond_enlace_tren"] == "Deje"
    assert filas_desc[2]["cond_enlace_hora"] == "06:00"

    # Fila 3: Tren 7402 (04:00, turno 534)
    assert filas_desc[3]["nro_tren"] == "7402"
    assert filas_desc[3]["cond_turno"] == "534"
    assert filas_desc[3]["cond_enlace_tren"] == "5307"
    assert filas_desc[3]["cond_enlace_hora"] == "04:34"

    # 2. Importar cuadro horario SOFSE con fila "Sigue con" y "Sale" para tren 1121 -> 1138 (09:32)
    xlsx_itin = tmp_path / "Itinerario_DIC25_Habil.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "DIC25"
    ws.append(["Km. entre", "Km. Desde PC", "Tren N°", "1121", "5307"])
    ws.append(["0,00", "0,00", "Plaza Constitución", "23:30:00", "04:34:00"])
    ws.append(["16,80", "16,80", "Temperley", "23:55:00", "05:00:00"])
    ws.append(["", "", "Formación", 9, 16])
    ws.append(["", "", "Sigue con", 1138, 5432])
    ws.append(["", "", "Sale", "09:32:00", "06:10:00"])
    wb.save(xlsx_itin)

    ins = rs.importar_paradas_tren_excel(str(xlsx_itin), itinerario_default="DIC25", regimen_default="H")
    assert ins >= 4

    # 3. Sábana Ascendente (Salidas de PC)
    filas_asc = rs.generar_sabana_pc(
        fecha_target_iso="2026-12-10",
        sentido="ASC",
        tipo_dia="HABIL",
        itinerarios=["DIC25"],
    )
    # Tren 1321 (00:50: 70), Tren 5307 (04:34: 534, 736), Tren 1121 (23:30: 317)
    assert [f["nro_tren"] for f in filas_asc] == ["1321", "5307", "5307", "1121"]
    assert filas_asc[1]["para_tren"] == "5432"
    assert filas_asc[1]["para_hora"] == "06:10"
    assert filas_asc[1]["cond_enlace_tren"] == "7402"
    assert filas_asc[1]["cond_enlace_hora"] == "04:00"
    assert filas_asc[3]["para_tren"] == "1138"
    assert filas_asc[3]["para_hora"] == "09:32"

    # 4. Ventana horaria con cruce de medianoche (23:00 -> 02:00)
    filas_cruce = rs.generar_sabana_pc(
        fecha_target_iso="2026-12-10",
        sentido="ASC",
        tipo_dia="HABIL",
        itinerarios=["DIC25"],
        hora_desde="23:00",
        hora_hasta="02:00",
    )
    # 1121 (23:30) debe aparecer ANTES que 1321 (00:50), y 5307 (04:34) queda afuera
    assert [f["nro_tren"] for f in filas_cruce] == ["1121", "1321"]

    # 5. Exportación a Excel con ambas hojas y encabezado unificado PERSONAL
    out_xlsx = tmp_path / "sabana_export.xlsx"
    xs.export_sabana_pc(
        filas_desc=filas_desc,
        filas_asc=filas_asc,
        fecha_iso="2026-12-10",
        tipo_dia="Día Hábil",
        output_path=str(out_xlsx),
    )
    assert out_xlsx.exists() and out_xlsx.stat().st_size > 0
    wb_out = openpyxl.load_workbook(out_xlsx)
    assert "Sábana Descendente (PC)" in wb_out.sheetnames
    assert "Sábana Ascendente (PC)" in wb_out.sheetnames
    ws_d = wb_out["Sábana Descendente (PC)"]
    assert ws_d["E2"].value == "PERSONAL"
    assert ws_d["A4"].value == "4030"
    ws_a = wb_out["Sábana Ascendente (PC)"]
    assert ws_a["E2"].value == "PARA TREN / HORA EN"
    assert ws_a["H2"].value == "PERSONAL"
